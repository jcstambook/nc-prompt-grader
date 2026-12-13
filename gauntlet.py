"""Run a blinded prompt tournament against NeuralConsult-generated questions."""

import argparse
from collections import Counter
from datetime import date
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from concurrent.futures import ThreadPoolExecutor
from statistics import mean
import subprocess
import sys
from tempfile import NamedTemporaryFile
from urllib.request import Request, urlopen

from prompts import (
    ABLATE_PROMPT, AUDIT, BASE, DIMENSIONS, GATES, ITEM_SCHEMA, MEASURED, MIN_DISCRIMINATION, MIN_NICHE, PANEL_ROLES, PANELS,
    QUALITY_TARGET, REWORK, SEEDS, topic_list,
)


LETTERS = "ABCDE"
ROLES = ("generator", *PANEL_ROLES, "auditor", "ablation", "rewriter")
PARALLEL = int(os.environ.get("NC_PARALLEL", "6"))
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
    if not isinstance(columns, list):
        return False
    if columns and not valid_table(columns, options):
        return False
    return (
        isinstance(distractors, dict)
        and set(distractors) == set(LETTERS) - {answer}
        and all(has_text(text) for text in distractors.values())
    )


# Tables (2026-12-12, "it still can't do tables"): 2-6 headed columns; a cell is an arrow (↑, ↑↑, ↔),
# a short word ("No change") or a number. Was: exactly 4 columns of single arrows, else the item was dropped.
MIN_COLUMNS, MAX_COLUMNS, MAX_CELL = 2, 6, 40
ARROW_CELLS = re.compile(r"[↑↓↔]{1,2}(?:\s+[↑↓↔]{1,2})+")


def cells(text):
    """One option's table row: cells split on "|", or on spaces when every cell is an arrow."""
    text = text.strip()
    if "|" in text:
        return [cell.strip() for cell in text.strip("|").split("|")]
    return text.split() if ARROW_CELLS.fullmatch(text) else [text]


def valid_table(columns, options):
    if not MIN_COLUMNS <= len(columns) <= MAX_COLUMNS or not all(has_text(label) for label in columns):
        return False
    if len({normalize(label) for label in columns}) != len(columns):
        return False
    rows = [cells(text) for text in options.values()]
    return all(len(row) == len(columns) and all(0 < len(cell) <= MAX_CELL for cell in row) for row in rows)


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

    blind, panel, audits = {}, {}, {}
    calibration = current_calibration()
    if items:
        options_only = [{"slot": q["slot"], "columns": q["columns"], "options": q["options"]} for q in visible]
        if calibration:
            # Calibrated (calibrate.py fit passed acceptance): the solver ladder replaces skimmer/novice, and its
            # top rung is the expert whose answer must match the key.
            import calibrate
            jobs = [Job(f"{name}-{rung}", f"ladder_{rung}", calibrate.rung_prompt(rung),
                        {"questions": options_only if rung == "cue" else visible}) for rung in calibrate.RUNGS]
            answers = yield jobs
            ladder = {job.role.removeprefix("ladder_"): records(raw, "reviews", count) for job, raw in zip(jobs, answers)}
            panel = {"solver": ladder[calibrate.EXPERT], "cue": ladder["cue"], "ladder": ladder}
            shortcut_reviews = {rung: list(ladder[rung].values()) for rung in calibrate.RUNGS[:4]}
        else:
            jobs = [Job(f"{name}-{'solve' if role == 'solver' else role}", role, text,
                        {"questions": options_only if role == "cue" else visible})
                    for role, text in PANEL_ROLES.items()]
            answers = yield jobs
            panel = {job.role: records(raw, "reviews", count) for job, raw in zip(jobs, answers)}
            shortcut_reviews = {role: list(panel[role].values()) for role in ("skimmer", "novice")}
        blind = panel["solver"]
        audits = records((yield Job(f"{name}-audit", "auditor", AUDIT, {
            "assigned_topics": dict(enumerate(topics, 1)),
            "questions_with_key": list(items.values()),
            "blind_reviews": list(blind.values()),
            "shortcut_reviews": shortcut_reviews,
        })), "reviews", count)

    # Ablation (2026-12-13): the expert re-answers each stem with its deciding detail removed. Still reaching the
    # key means the question never needed the intended reasoning (recall or pattern-match shortcut).
    ablated = {}
    if items:
        stripped = {slot: audits[slot]["ablated_stem"] for slot, item in items.items()
                    if has_text(audits.get(slot, {}).get("ablated_stem"))
                    and normalize(audits[slot]["ablated_stem"]) != normalize(item["stem"])}
        if stripped:
            ablated = records((yield Job(f"{name}-ablate", "ablation", ABLATE_PROMPT, {"questions": [
                {"slot": slot, "stem": text, "columns": items[slot]["columns"], "options": items[slot]["options"]}
                for slot, text in stripped.items()
            ]})), "reviews", count)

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
            cue = panel.get("cue", {}).get(slot, {})
            if cue.get("answer") == item["answer"] and normalize(str(cue.get("cue", "none"))) not in ("", "none"):
                failures.append("option_cue")
        dimensions = audit.get("dimensions")
        valid_dimensions = isinstance(dimensions, dict) and all(
            type(dimensions.get(field)) is int and 0 <= dimensions[field] <= TOP_SCORE
            for field in DIMENSIONS
        )
        if item and not valid_dimensions:
            failures.append("invalid_dimension_scores")
        if item and not failures:
            stripped_answer = ablated.get(slot, {}).get("answer")
            if not letter(stripped_answer):
                failures.append("no_ablation")
            elif stripped_answer == item["answer"]:
                failures.append("shortcut_path")
        predicted = None
        if "ladder" in panel:
            import calibrate
            shortcut = {rung: panel["ladder"][rung].get(slot, {}).get("answer") for rung in calibrate.RUNGS}
            shortcut = {rung: answer if letter(answer) else None for rung, answer in shortcut.items()}
            disc = 0
            if item:
                predicted = calibrate.predict(calibration["coefficients"], calibrate.features(item["answer"], shortcut))
                disc = difficulty_band(predicted)
                if not failures and predicted > TOO_EASY_PCT:
                    failures.append("too_easy")
        else:
            shortcut = {role: panel.get(role, {}).get(slot, {}).get("answer") for role in ("skimmer", "novice")}
            shortcut = {role: answer if letter(answer) else None for role, answer in shortcut.items()}
            disc = discrimination(item, shortcut) if item else 0
            if item and not failures and disc < MIN_DISCRIMINATION:
                failures.append("not_discriminating")
        if item and not failures and dimensions["niche"] < MIN_NICHE:
            failures.append("textbook_case")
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
        score = 0 if failures else round(sum(
            dimensions[field] * weight / TOP_SCORE for field, weight in DIMENSIONS.items()
        ) + disc * MEASURED["difficulty"] / TOP_SCORE, 2)
        results.append({
            "slot": slot, "topic": topic, "score": score, "failures": failures,
            "discrimination": disc, "predicted_pct": predicted, "shortcut": shortcut,
            "ablation_answer": ablated.get(slot, {}).get("answer"),
            "qualifies": not failures and score >= target,
            "identities": sorted(identities), "item": item, "blind": solved, "audit": audit,
        })
    return results


# Predicted share of real students answering right (calibrate.py). Bands: 3 = <=20%, 2 = <=35%, 1 = <=50%.
TOO_EASY_PCT = 35


def difficulty_band(predicted):
    return 3 if predicted <= 20 else 2 if predicted <= TOO_EASY_PCT else 1 if predicted <= 50 else 0


def current_calibration():
    """An accepted calibration, or None (then the skimmer/novice panel scores difficulty)."""
    import calibrate
    return calibrate.load_calibration()


def discrimination(item, shortcut):
    """0-3 from the shortcut solvers' answers: 0 both right, 1 one wrong, 2 both wrong,
    3 both wrong on the same distractor (a real attractor, the mark of a designed trap)."""
    wrong = [answer for answer in shortcut.values() if answer != item["answer"]]
    if len(wrong) < 2:
        return len(wrong)
    return 3 if wrong[0] == wrong[1] and wrong[0] in LETTERS else 2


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
        "discrimination": round(mean(result.get("discrimination", 0) for result in results), 2),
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
            {"score": result["score"], "repair": str(result["audit"].get("repair", ""))[:600],
             "key": (result["item"] or {}).get("answer"), "shortcut_answers": result.get("shortcut"),
             "predicted_pct_correct": result.get("predicted_pct"),
             "failures": result["failures"]}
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
        options = [key for key in ranked(rows) + list(MEASURED) + list(DIMENSIONS) if key not in used]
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


# Ratchet (2026-12-13, Carter: "keeps the prompts constantly refining to a high bar"). bar.json carries the
# champion and the pass mark between tournaments. The champion competes in every new tournament and is
# re-measured on the holdout; a challenger is promoted only by outranking it there, and each promotion raises
# the mark to the new champion's median qualifying score (at most +RATCHET_STEP, capped at MAX_BAR). It never
# goes down, so each champion has to beat a better one than the last.
BAR_FILE = Path(os.environ.get("NC_BAR", Path(__file__).resolve().parent / "bar.json"))
MAX_BAR, RATCHET_STEP = 97, 3


def load_bar(path=None):
    try:
        bar = json.loads(Path(path or BAR_FILE).read_text())
    except (OSError, ValueError):
        bar = {}
    return {"target": max(QUALITY_TARGET, bar.get("target", QUALITY_TARGET)),
            "champion": bar.get("champion"), "history": bar.get("history", [])}


def ratchet(bar, report, run_id, today):
    """New bar after a finished tournament. Same run twice changes nothing."""
    if any(entry.get("run") == run_id for entry in bar["history"]):
        return bar
    leader = report["holdout"][0]
    before = bar["target"]
    entry = {"run": run_id, "date": today, "leader": leader["candidate"], "target_before": before,
             "promoted": bool(report.get("promoted"))}
    bar = {**bar, "history": [*bar["history"], entry]}
    if entry["promoted"]:
        passed = sorted(r["score"] for r in leader["results"] if r["qualifies"])
        median = passed[len(passed) // 2] if passed else before
        bar["target"] = min(MAX_BAR, max(before, min(before + RATCHET_STEP, int(median))))
        bar["champion"] = {"strategy": leader["strategy"], "qualifying": leader["qualifying"],
                           "slots": leader["slots"], "median": median, "promoted": today, "run": run_id}
    entry["target_after"] = bar["target"]
    return bar


def tournament(config):
    rounds, count, target = (config[key] for key in ("rounds", "items", "target"))
    candidates = {name: Candidate(name, strategy) for name, strategy in SEEDS.items()}
    if (config.get("champion") or {}).get("strategy") is not None:
        candidates["champion"] = Candidate("champion", config["champion"]["strategy"])
    baseline = candidates["baseline"]
    development = []
    identities_seen = {}
    for index in range(rounds + 1):
        stage = f"round-{index + 1}"
        summaries = []
        everyone = yield from lockstep([evaluate(c, stage, PANELS[index][:count], target) for c in candidates.values()])
        for candidate, results in zip(candidates.values(), everyone):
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
            **({"inspiration": config["inspiration"]} if config.get("inspiration") else {}),
            "assigned_targets": assigned_targets(board),
            "field_scores": [
                {key: row[key] for key in ("candidate", "qualifying", "valid", "mean", "discrimination", "failures")}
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
    if "champion" in candidates and "champion" not in finalists:
        finalists["champion"] = candidates["champion"]  # re-measured on the holdout under today's bar
    final = []
    development_identities = set().union(*identities_seen.values())
    everyone = yield from lockstep([
        evaluate(candidate, "holdout", PANELS[-1][:count], target, development_identities)
        for candidate in finalists.values()
    ])
    final = [summarize(candidate, results) for candidate, results in zip(finalists.values(), everyone)]
    board = rank(final)
    leader = board[0]
    return {
        "config": config, "development": development, "holdout": board,
        "leader": leader["candidate"],
        "qualified_winner": leader["qualifying"] / count >= MIN_QUALIFYING_FRACTION,
        # Promotion = a qualified leader that outranked the sitting champion on the holdout.
        "promoted": leader["qualifying"] / count >= MIN_QUALIFYING_FRACTION and leader["candidate"] != "champion",
    }


def lockstep(workflows):
    """Drive several evaluate() coroutines at once: each step yields every pending job as one batch,
    so a batch can run in parallel. Returns their results in order."""
    flat = lambda request: request if isinstance(request, list) else [request]
    pending, results = {}, [None] * len(workflows)
    for index, workflow in enumerate(workflows):
        try:
            pending[index] = next(workflow)
        except StopIteration as done:
            results[index] = done.value
    while pending:
        batch = [job for request in pending.values() for job in flat(request)]
        answers = iter((yield batch))
        for index in list(pending):
            request = pending[index]
            reply = [next(answers) for _ in flat(request)]
            try:
                pending[index] = workflows[index].send(reply if isinstance(request, list) else reply[0])
            except StopIteration as done:
                results[index] = done.value
                del pending[index]
    return results


def checkpoint(directory):
    """Replay saved responses. Returns (pending jobs, None) or (None, report); a lone job request is a
    one-job batch."""
    config = json.loads((directory / "config.json").read_text(encoding="utf-8"))
    workflow = tournament(config)
    try:
        request = next(workflow)
        while True:
            jobs = request if isinstance(request, list) else [request]
            files = [directory / "responses" / f"{job.token}.txt" for job in jobs]
            missing = [job for job, file in zip(jobs, files) if not file.exists()]
            if missing:
                return missing, None
            replies = [parse_object(file.read_text(encoding="utf-8")) for file in files]
            request = workflow.send(replies if isinstance(request, list) else replies[0])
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
    bar_path = Path(report["config"].get("bar") or BAR_FILE)
    bar = ratchet(load_bar(bar_path), report, str(directory.resolve()), date.today().isoformat())
    write_atomic(bar_path, as_json(bar) + "\n")
    last = bar["history"][-1]
    if last["promoted"]:
        print(f"Promoted {report['leader']} to champion; bar {last['target_before']} → {last['target_after']}")
    else:
        print(f"No promotion; bar stays {bar['target']}")
    for row in report["holdout"]:
        print(f"  {row['candidate']}: {row['qualifying']}/{row['slots']} at target, "
              f"lower quartile {row['lower_quartile']:g}, mean {row['mean']:g}")
    print(f"Exports: {directory.resolve()}")


def show_job(directory, jobs):
    job = jobs[0]
    prompt = directory / "pending-prompt.txt"
    write_atomic(prompt, job.text)
    more = f" (+{len(jobs) - 1} more in this batch)" if len(jobs) > 1 else ""
    print(f"Pending {job.role}: {job.token}{more}\nPrompt: {prompt.resolve()}")
    print(f"After receiving a response, run: python3 gauntlet.py submit RUN_DIR {job.token} RESPONSE_FILE")


CLAUDE = os.environ.get("CLAUDE_BIN", "claude")
CLAUDE_SYSTEM = ("You are one stage of an automated pipeline that writes and checks USMLE Step 1 questions. "
                 "Follow the instructions exactly and reply with the requested JSON only: no tools, no commentary.")


def request_claude(job, model):
    """`claude:<model>[:<effort>]` runs headless Claude Code on the subscription (2026-12-12, Carter: "you yourself
    evaluate prompts temporarily"), no tools, no settings, so hooks/CLAUDE.md can't leak into the answer."""
    _, name, *effort = model.split(":")
    command = [CLAUDE, "-p", "--model", name, "--tools", "", "--setting-sources", "", "--strict-mcp-config",
               "--no-session-persistence", "--output-format", "text", "--system-prompt", CLAUDE_SYSTEM]
    if effort:
        command += ["--effort", effort[0]]
    for attempt in range(3):
        done = subprocess.run(command, input=job.text, capture_output=True, text=True, timeout=1500,
                              cwd=os.environ.get("NC_CLAUDE_CWD", "/tmp"))
        if done.returncode == 0 and has_text(done.stdout):
            reply = parse_object(done.stdout)
            # Malformed JSON, an "error" note or an empty item list (12-12: Sonnet's generator hit false-positive
            # safety stops on 11 of 16 sets and returned {"items": []}) → retry, then stop the run loudly
            # instead of scoring zeros.
            if reply and not reply.get("error") and (job.role != "generator" or reply.get("items")):
                return done.stdout
            error = str(reply.get("error") or "no usable JSON")[:300] if done.returncode == 0 else ""
        error = error or (done.stderr or done.stdout).strip()[-300:]
    raise ValueError(f"{job.role} via claude failed: {error}")


def request_model(job, model):
    if model.startswith("claude:"):
        return request_claude(job, model)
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


def role_model(role):
    model = os.environ.get(f"NC_{role.upper()}_MODEL")
    if not model and role == "ablation":  # the expert answers the stripped stems
        model = os.environ.get("NC_SOLVER_MODEL")
        if not model and current_calibration():
            import calibrate
            model = calibrate.rung_model(calibrate.EXPERT)
    if not model and role.startswith("ladder_"):
        import calibrate
        model = calibrate.rung_model(role.removeprefix("ladder_"))
    return model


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
    init.add_argument("--inspiration", type=Path, action="append", default=[],
                      help="a prompt file the rewriter treats as its main source (repeatable)")
    init.add_argument("--quality-target", "--target", dest="target", type=bounded(1, 100), default=None,
                      help="minimum question score (default: the ratcheted bar in bar.json)")
    init.add_argument("--bar", type=Path, default=None, help="ratchet file (default: bar.json beside this script)")
    init.add_argument("--no-champion", action="store_true", help="leave the sitting champion out of this run")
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
            bar_path = (args.bar or BAR_FILE).resolve()
            bar = load_bar(bar_path)
            config = {key: getattr(args, key) for key in ("rounds", "items")}
            config["target"] = args.target if args.target is not None else bar["target"]
            config["bar"] = str(bar_path)
            config["champion"] = None if args.no_champion else bar["champion"]
            config["inspiration"] = [{"label": path.stem, "text": path.read_text().strip()} for path in args.inspiration]
            write_atomic(directory / "config.json", as_json(config) + "\n")

        jobs, report = checkpoint(directory)
        if args.command == "submit":
            job = next((job for job in jobs or () if job.token == args.token), None)
            if not job:
                raise ValueError("response token does not match a current pending job")
            raw = sys.stdin.read() if args.response == Path("-") else args.response.read_text(encoding="utf-8")
            if not raw.strip():
                raise ValueError("response is empty")
            write_atomic(directory / "responses" / f"{job.token}.txt", raw)
            jobs, report = checkpoint(directory)

        while jobs and args.command == "run":
            ready = [(job, role_model(job.role)) for job in jobs]
            ready = [(job, model) for job, model in ready if model]
            if not ready:
                break

            def answer(pair):
                job, model = pair
                print(f"Running {job.role}: {job.token}", flush=True)
                try:
                    write_atomic(directory / "responses" / f"{job.token}.txt", request_model(job, model))
                    return None
                except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
                    return f"{job.token}: {exc}"

            with ThreadPoolExecutor(max_workers=max(1, PARALLEL)) as pool:
                errors = [error for error in pool.map(answer, ready) if error]
            if errors:
                raise ValueError("; ".join(errors))
            jobs, report = checkpoint(directory)
            if jobs and all(not role_model(job.role) for job in jobs):
                break

        if jobs:
            show_job(directory, jobs)
        else:
            export(directory, report)
            (directory / "pending-prompt.txt").unlink(missing_ok=True)
    except (OSError, ValueError, KeyError, IndexError, TypeError) as exc:
        print(f"Gauntlet stopped: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
