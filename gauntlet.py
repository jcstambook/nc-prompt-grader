"""Run a blinded prompt tournament against NeuralConsult-generated questions."""

import argparse
from collections import Counter
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from statistics import mean
import sys
from tempfile import NamedTemporaryFile
from urllib.request import Request, urlopen

from prompts import (
    AUDIT, BASE, BLIND, DIMENSIONS, GATES, ITEM_SCHEMA, PANELS, QUALITY_TARGET, REWORK, SEEDS, topic_list,
)


LETTERS = "ABCDE"
ROLES = ("generator", "solver", "auditor", "rewriter")
MIN_QUALIFYING_FRACTION = 0.6
BLIND_FIELDS = ("reasoning", "runner_up", "giveaway")
TOP_SCORE = 3


@dataclass(frozen=True)
class Candidate:
    name: str
    strategy: str
    parents: tuple = ()


@dataclass(frozen=True)
class Job:
    name: str
    role: str
    instruction: str
    data: dict

    @property
    def token(self):
        digest = sha256(as_json([self.role, self.text]).encode()).hexdigest()[:16]
        return f"{self.name}-{digest}"

    @property
    def text(self):
        if not self.data:
            return self.instruction + "\n"
        return f"{self.instruction}\n\nInput data (JSON)\n{as_json(self.data)}\n"


def as_json(value):
    return json.dumps(value, indent=2, ensure_ascii=False, sort_keys=True)


def write_atomic(path, content):
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as file:
        temporary = Path(file.name)
        try:
            file.write(content)
            file.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def parse_object(raw):
    raw = raw.strip().removeprefix("\ufeff")
    fenced = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", raw, re.DOTALL | re.IGNORECASE)
    try:
        value = json.loads(fenced[1] if fenced else raw)
    except (ValueError, RecursionError):
        return {}
    return value if isinstance(value, dict) else {}


def records(value, field, count):
    """Index unambiguous in-range slots. A duplicate invalidates its slot."""
    entries = value.get(field)
    if not isinstance(entries, list):
        return {}
    entries = [
        entry for entry in entries
        if isinstance(entry, dict) and type(entry.get("slot")) is int
        and 1 <= entry["slot"] <= count
    ]
    counts = Counter(entry["slot"] for entry in entries)
    return {entry["slot"]: entry for entry in entries if counts[entry["slot"]] == 1}


def has_text(value):
    return isinstance(value, str) and bool(value.strip())


def letter(value):
    return isinstance(value, str) and value in tuple(LETTERS)


def valid_item(item):
    if not item or not all(has_text(item.get(field)) for field in ("stem", "explanation")):
        return False
    options, answer = item.get("options"), item.get("answer")
    columns, distractors = item.get("columns"), item.get("distractors")
    if not letter(answer) or not isinstance(options, dict) or set(options) != set(LETTERS):
        return False
    if not all(has_text(text) for text in options.values()):
        return False
    options_text = [normalize(text) for text in options.values()]
    if len(set(options_text)) != len(LETTERS):
        return False
    if not isinstance(columns, list) or len(columns) not in (0, 4):
        return False
    if columns and (
        not all(has_text(label) for label in columns)
        or len({normalize(label) for label in columns}) != 4
        or not all(re.fullmatch(r"[↑↓↔](?:\s+[↑↓↔]){3}", text.strip()) for text in options.values())
    ):
        return False
    return (
        isinstance(distractors, dict)
        and set(distractors) == set(LETTERS) - {answer}
        and all(has_text(text) for text in distractors.values())
    )


def normalize(text):
    return " ".join(re.findall(r"[^\W_]+|[↑↓↔]", text.casefold()))


def generator_instruction(strategy, topics=None):
    parts = [BASE, strategy and f"Method: {strategy}", topics and topic_list(topics), ITEM_SCHEMA]
    return "\n\n".join(part for part in parts if part)


def evaluate(candidate, stage, topics, target, seen=()):
    count = len(topics)
    name = f"{stage}-{candidate.name}"
    generated = yield Job(f"{name}-generate", "generator", generator_instruction(candidate.strategy, topics), {})
    received = records(generated, "items", count)
    items = {slot: item for slot, item in received.items() if valid_item(item)}
    item_fields = ("slot", "stem", "columns", "options")
    visible = [{field: item[field] for field in item_fields} for item in items.values()]

    blind, audits = {}, {}
    if items:
        blind = records((yield Job(f"{name}-solve", "solver", BLIND, {
            "questions": visible
        })), "reviews", count)
        audits = records((yield Job(f"{name}-audit", "auditor", AUDIT, {
            "assigned_topics": dict(enumerate(topics, 1)),
            "questions_with_key": list(items.values()),
            "blind_reviews": list(blind.values()),
        })), "reviews", count)

    results = []
    known = set(seen)
    for slot, topic in enumerate(topics, 1):
        item = items.get(slot)
        solved = blind.get(slot, {})
        audit = audits.get(slot, {})
        gates = audit.get("gates")
        gate_failures = [
            gate for gate in GATES if not isinstance(gates, dict) or gates.get(gate) is not True
        ]
        if item is None:
            failures = ["invalid_or_missing_item"]
        else:
            failures = gate_failures
            if solved.get("answer") != item["answer"] or not all(
                has_text(solved.get(field)) for field in BLIND_FIELDS
            ):
                failures.append("independent_solution")
            if not all(has_text(audit.get(field)) for field in ("evidence", "repair", "fingerprint")):
                failures.append("missing_audit_evidence")
        dimensions = audit.get("dimensions")
        valid_dimensions = isinstance(dimensions, dict) and all(
            type(dimensions.get(field)) is int and 0 <= dimensions[field] <= TOP_SCORE
            for field in DIMENSIONS
        )
        if item and not valid_dimensions:
            failures.append("invalid_dimension_scores")
        fingerprint = normalize(audit["fingerprint"]) if has_text(audit.get("fingerprint")) else ""
        identities = set()
        if item:
            identities.add(f"stem:{normalize(item['stem'])}")
        if fingerprint:
            identities.add(f"mechanism:{fingerprint}")
        if identities & known:
            failures.append("repeated_item")
        if not failures:
            known.update(identities)
        score = 0 if failures else sum(
            dimensions[field] * weight / TOP_SCORE for field, weight in DIMENSIONS.items()
        )
        results.append({
            "slot": slot, "topic": topic, "score": score, "failures": failures,
            "qualifies": not failures and score >= target,
            "identities": sorted(identities), "item": item, "blind": solved, "audit": audit,
        })
    return results


def summarize(candidate, results):
    scores = sorted(result["score"] for result in results)
    lower_quartile = scores[(len(scores) - 1) // 4]
    return {
        "candidate": candidate.name,
        "parents": candidate.parents,
        "strategy": candidate.strategy,
        "qualifying": sum(result["qualifies"] for result in results),
        "valid": sum(not result["failures"] for result in results),
        "slots": len(results),
        "mean": round(mean(scores), 2),
        "lower_quartile": lower_quartile,
        "failures": dict(Counter(failure for result in results for failure in result["failures"])),
        "results": results,
    }


def rank(summaries):
    return sorted(summaries, key=lambda row: (
        -row["qualifying"], -row["lower_quartile"], -row["mean"], -row["valid"], row["candidate"],
    ))


def feedback(summary):
    return {
        "candidate": summary["candidate"],
        "strategy": summary["strategy"],
        "qualifying": summary["qualifying"],
        "mean": summary["mean"],
        "failures": summary["failures"],
        "item_feedback": [
            {"score": result["score"], "repair": str(result["audit"].get("repair", ""))[:600]}
            for result in summary["results"]
        ],
    }


def assigned_targets(board):
    """Most common misses first: repair the leader's, mutate the field's, blend both parents'."""
    def ranked(rows):
        counts = Counter()
        for row in rows:
            counts.update(row["failures"])
        return [key for key, _ in counts.most_common()]
    picks, used = {}, set()
    for variant, rows in zip(("repair", "mutate", "blend"), (board[:1], board, board[:2])):
        options = [key for key in ranked(rows) + list(DIMENSIONS) if key not in used]
        picks[variant] = options[0]
        used.add(options[0])
    return picks


def proposal_text(proposal):
    """A rewriter proposal is {method, verification}; plain strings are accepted too.
    Same caps as the hosted modeler, so an evolved prompt stays near 1,500 characters."""
    if isinstance(proposal, dict):
        method, check = proposal.get("method"), proposal.get("verification")
        if not (has_text(method) and has_text(check)) or len(method) > 450 or len(check) > 180:
            return ""
        return f"{method.strip()}\nBefore finalizing: {check.strip()}"
    return proposal.strip() if has_text(proposal) and len(proposal) <= 630 else ""


def tournament(config):
    rounds, count, target = (config[key] for key in ("rounds", "items", "target"))
    candidates = {name: Candidate(name, strategy) for name, strategy in SEEDS.items()}
    baseline = candidates["baseline"]
    development = []
    identities_seen = {}
    for index in range(rounds + 1):
        stage = f"round-{index + 1}"
        summaries = []
        for candidate in candidates.values():
            results = yield from evaluate(candidate, stage, PANELS[index][:count], target)
            identities_seen.setdefault(candidate.name, set()).update(
                identity for result in results if not result["failures"] for identity in result["identities"]
            )
            summaries.append(summarize(candidate, results))
        board = rank(summaries)
        development.append(board)
        parents = [candidates[row["candidate"]] for row in board[:2]]
        if index == rounds:
            break
        rewrites = yield Job(f"{stage}-rework", "rewriter", REWORK, {
            "fixed_rules": BASE, "parents": [feedback(row) for row in board[:2]],
            "assigned_targets": assigned_targets(board),
            "field_scores": [
                {key: row[key] for key in ("candidate", "qualifying", "valid", "mean", "failures")}
                for row in board
            ],
        })
        candidates = {parent.name: parent for parent in parents}
        known_strategies = {normalize(parent.strategy) for parent in parents}
        for variant, fallback in zip(("repair", "mutate", "blend"), tuple(SEEDS.values())[1:]):
            strategy = proposal_text(rewrites.get(variant))
            if not strategy or normalize(strategy) in known_strategies:
                misses = ", ".join(board[0]["failures"]) or "none recorded"
                strategy = f"{fallback}\nBefore finalizing, check for the most common misses so far: {misses}."
            known_strategies.add(normalize(strategy))
            name = f"r{index + 2}-{variant}"
            lineage = parents if variant == "blend" else parents[:1]
            candidates[name] = Candidate(name, strategy.strip(), tuple(parent.name for parent in lineage))

    finalists = {candidate.name: candidate for candidate in [baseline, *parents]}
    final = []
    development_identities = set().union(*identities_seen.values())
    for candidate in finalists.values():
        results = yield from evaluate(
            candidate, "holdout", PANELS[-1][:count], target, development_identities,
        )
        final.append(summarize(candidate, results))
    board = rank(final)
    leader = board[0]
    return {
        "config": config, "development": development, "holdout": board,
        "leader": leader["candidate"],
        "qualified_winner": leader["qualifying"] / count >= MIN_QUALIFYING_FRACTION,
    }


def checkpoint(directory):
    config = json.loads((directory / "config.json").read_text(encoding="utf-8"))
    workflow = tournament(config)
    try:
        job = next(workflow)
        while True:
            response = directory / "responses" / f"{job.token}.txt"
            if not response.exists():
                return job, None
            job = workflow.send(parse_object(response.read_text(encoding="utf-8")))
    except StopIteration as done:
        return None, done.value


def export(directory, report):
    best = report["holdout"][0]
    learner_items = [
        {key: result["item"][key] for key in ("slot", "stem", "columns", "options")}
        for result in best["results"] if result["qualifies"]
    ]
    solutions = [
        {key: result["item"][key] for key in ("slot", "answer", "explanation", "distractors")}
        for result in best["results"] if result["qualifies"]
    ]
    write_atomic(directory / "report.json", as_json(report) + "\n")
    leader = "\n\n".join(part for part in (BASE, best["strategy"] and f"Method: {best['strategy']}") if part)
    write_atomic(directory / "leader-prompt.txt", leader + "\n\nThen list the topics, one per line.\n")
    write_atomic(directory / "practice.json", as_json({"items": learner_items}) + "\n")
    write_atomic(directory / "solutions.json", as_json({"solutions": solutions}) + "\n")
    status = "Qualified winner" if report["qualified_winner"] else "Leader below the qualification threshold"
    print(f"{status}: {report['leader']}")
    for row in report["holdout"]:
        print(f"  {row['candidate']}: {row['qualifying']}/{row['slots']} at target, "
              f"lower quartile {row['lower_quartile']:g}, mean {row['mean']:g}")
    print(f"Exports: {directory.resolve()}")


def show_job(directory, job):
    prompt = directory / "pending-prompt.txt"
    write_atomic(prompt, job.text)
    print(f"Pending {job.role}: {job.token}\nPrompt: {prompt.resolve()}")
    print(f"After receiving a response, run: python3 gauntlet.py submit RUN_DIR {job.token} RESPONSE_FILE")


def request_model(job, model):
    role = job.role.upper()
    base = os.environ.get(f"NC_{role}_BASE_URL", os.environ.get("NC_BASE_URL", "https://api.openai.com/v1"))
    key = os.environ.get(f"NC_{role}_API_KEY", os.environ.get("NC_API_KEY"))
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    payload = {"model": model, "messages": [{"role": "user", "content": job.text}]}
    request = Request(
        base.rstrip("/") + "/chat/completions", data=json.dumps(payload).encode(), headers=headers,
    )
    with urlopen(request, timeout=180) as response:
        result = json.load(response)
    choice = result["choices"][0]
    if choice.get("finish_reason") in {"length", "content_filter"}:
        raise ValueError(f"{job.role} response ended early ({choice['finish_reason']})")
    content = choice["message"]["content"]
    if not has_text(content):
        raise ValueError(f"{job.role} endpoint returned no message content")
    return content


def bounded(lower, upper):
    def parse(value):
        number = int(value)
        if not lower <= number <= upper:
            raise argparse.ArgumentTypeError(f"expected an integer from {lower} through {upper}")
        return number
    return parse


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    init = commands.add_parser("init", help="create a new tournament")
    init.add_argument("--rounds", type=bounded(0, 2), default=2, help="number of rework rounds")
    init.add_argument("--items", type=bounded(3, 6), default=6, help="slots per candidate per panel")
    init.add_argument("--quality-target", "--target", dest="target", type=bounded(1, 100), default=QUALITY_TARGET,
                      help="minimum structural question-quality score")
    step = commands.add_parser("step", help="write the next prompt or export the finished report")
    submit = commands.add_parser("submit", help="save an externally generated response")
    run = commands.add_parser("run", help="automate configured roles and pause at the next manual role")
    for command in (init, step, submit, run):
        command.add_argument("directory", metavar="RUN_DIR", type=Path)
    submit.add_argument("token")
    submit.add_argument("response", type=Path)
    args = parser.parse_args(argv)
    directory = args.directory
    try:
        if args.command == "init":
            directory.mkdir(parents=True)
            (directory / "responses").mkdir()
            config = {key: getattr(args, key) for key in ("rounds", "items", "target")}
            write_atomic(directory / "config.json", as_json(config) + "\n")

        job, report = checkpoint(directory)
        if args.command == "submit":
            if not job or args.token != job.token:
                raise ValueError("response token does not match the current pending job")
            raw = sys.stdin.read() if args.response == Path("-") else args.response.read_text(encoding="utf-8")
            if not raw.strip():
                raise ValueError("response is empty")
            write_atomic(directory / "responses" / f"{job.token}.txt", raw)
            job, report = checkpoint(directory)

        while job and args.command == "run":
            model = os.environ.get(f"NC_{job.role.upper()}_MODEL")
            if not model:
                break
            print(f"Running {job.role}: {job.token}", flush=True)
            raw = request_model(job, model)
            write_atomic(directory / "responses" / f"{job.token}.txt", raw)
            job, report = checkpoint(directory)

        if job:
            show_job(directory, job)
        else:
            export(directory, report)
            (directory / "pending-prompt.txt").unlink(missing_ok=True)
    except (OSError, ValueError, KeyError, IndexError, TypeError) as exc:
        print(f"Gauntlet stopped: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
