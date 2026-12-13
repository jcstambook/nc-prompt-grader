"""Calibrate the gauntlet's difficulty signal against real questions with a known % correct.

  python3 calibrate.py ladder [--max-calls 40] [--batch 10]   # answer uncached anchors with the solver ladder
  python3 calibrate.py fit                                     # regression + 5-fold CV → anchors/calibration.json
  python3 calibrate.py mine                                    # describe what makes the hardest anchors hard

The ladder is five headless-Claude rungs of rising strength plus an options-only guesser. Each rung answers
every anchor once; the rungs' right/wrong pattern is regressed onto logit(% correct). The fit only drives the
gauntlet once 5-fold CV clears the acceptance bar (Spearman >= 0.5, MAE <= 15 points, n >= 120). Until then
the gauntlet keeps its old skimmer/novice discrimination score.
"""
import argparse
import json
import math
import os
import subprocess
import sys
from datetime import date
from pathlib import Path

import anchors as bank
from gauntlet import Job, has_text, parse_object, records, request_model, write_atomic
from prompts import BLIND, CUE, SKIM

ROOT = bank.ROOT
CACHE = ROOT / "ladder-cache.jsonl"
CALIBRATION = Path(os.environ.get("NC_CALIBRATION", ROOT / "calibration.json"))
DRAFT = ROOT / "inspiration-draft.txt"

# (rung, default model, prompt). Low rungs answer on first impression; high rungs work it out.
# r5 is the expert: on a generated question it must match the key.
LADDER = (
    ("r1", "claude:haiku", SKIM),
    ("r2", "claude:sonnet", SKIM),
    ("r3", "claude:sonnet:high", BLIND),
    ("r4", "claude:opus", BLIND),
    ("r5", "claude:opus:high", BLIND),
    ("cue", "claude:sonnet", CUE),
)
RUNGS = tuple(name for name, _, _ in LADDER)
EXPERT = "r5"
FEATURES = ("r1", "r2", "r3", "r4", "r5", "attractor", "cue")
ACCEPT = {"spearman": 0.5, "mae": 15.0, "n": 120}
RIDGE = 1.0


def rung_model(rung):
    return os.environ.get(f"NC_LADDER_{rung.upper()}_MODEL") or dict((n, m) for n, m, _ in LADDER)[rung]


def rung_prompt(rung):
    return dict((n, p) for n, _, p in LADDER)[rung]


def visible(row, slot, rung):
    if rung == "cue":
        return {"slot": slot, "columns": row.get("columns", []), "options": row["options"]}
    return {"slot": slot, "stem": row["stem"], "columns": row.get("columns", []), "options": row["options"]}


def ladder_job(rung, rows, name="ladder"):
    """One call: one rung answers a batch of questions (slots 1..n in batch order)."""
    return Job(f"{name}-{rung}", f"ladder_{rung}", rung_prompt(rung),
               {"questions": [visible(row, slot, rung) for slot, row in enumerate(rows, 1)]})


def read_answers(raw, count):
    reviews = records(parse_object(raw), "reviews", count)
    return {slot: str(review.get("answer", "")).strip().upper()[:1] for slot, review in reviews.items()}


# ---------- features (shared by real anchors and generated questions) ----------

def features(key, answers):
    """answers: {rung: letter}. Rung features are 1 when that rung was right. attractor = share of the five
    solver rungs that chose the same wrong letter (a designed trap pulls several solvers to one distractor)."""
    out = {rung: float(answers.get(rung) == key) for rung in RUNGS if rung != "cue"}
    wrong = [answers.get(rung) for rung in RUNGS[:5] if answers.get(rung) and answers.get(rung) != key]
    out["attractor"] = max((wrong.count(letter) for letter in set(wrong)), default=0) / 5
    out["cue"] = float(answers.get("cue") == key)
    return out


def vector(feature_row):
    return [1.0] + [feature_row[name] for name in FEATURES]


def logit(pct):
    p = min(max(pct / 100, 0.02), 0.98)
    return math.log(p / (1 - p))


def predict(coefficients, feature_row):
    z = sum(c * x for c, x in zip(coefficients, vector(feature_row)))
    return round(100 / (1 + math.exp(-z)), 1)


def solve(matrix, rhs):
    """Gaussian elimination with partial pivoting (no numpy on this Mac)."""
    n = len(rhs)
    a = [row[:] + [rhs[i]] for i, row in enumerate(matrix)]
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(a[r][col]))
        a[col], a[pivot] = a[pivot], a[col]
        if abs(a[col][col]) < 1e-12:
            raise ValueError("singular system")
        for r in range(n):
            if r != col:
                factor = a[r][col] / a[col][col]
                a[r] = [x - factor * y for x, y in zip(a[r], a[col])]
    return [a[i][n] / a[i][i] for i in range(n)]


def ridge(rows, ridge=RIDGE):
    """rows: [(feature_row, pct)]. Ridge on logit(pct); the intercept is not penalized."""
    xs = [vector(f) for f, _ in rows]
    ys = [logit(p) for _, p in rows]
    k = len(xs[0])
    xtx = [[sum(x[i] * x[j] for x in xs) + (ridge if i == j and i else 0) for j in range(k)] for i in range(k)]
    xty = [sum(x[i] * y for x, y in zip(xs, ys)) for i in range(k)]
    return solve(xtx, xty)


def ranks(values):
    order = sorted(range(len(values)), key=lambda i: values[i])
    out = [0.0] * len(values)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and values[order[j + 1]] == values[order[i]]:
            j += 1
        for k in range(i, j + 1):
            out[order[k]] = (i + j) / 2 + 1
        i = j + 1
    return out


def spearman(a, b):
    ra, rb = ranks(a), ranks(b)
    ma, mb = sum(ra) / len(ra), sum(rb) / len(rb)
    cov = sum((x - ma) * (y - mb) for x, y in zip(ra, rb))
    var = math.sqrt(sum((x - ma) ** 2 for x in ra) * sum((y - mb) ** 2 for y in rb))
    return cov / var if var else 0.0


def cross_validate(rows, folds=5):
    """rows: [(id, feature_row, pct)], folded by id so reruns are stable."""
    ordered = sorted(rows, key=lambda r: r[0])
    predicted, actual = [], []
    for fold in range(folds):
        test = [r for i, r in enumerate(ordered) if i % folds == fold]
        train = [(f, p) for i, (_, f, p) in enumerate(ordered) if i % folds != fold]
        if not test or len(train) < len(FEATURES) + 2:
            continue
        coefficients = ridge(train)
        for _, f, p in test:
            predicted.append(predict(coefficients, f))
            actual.append(p)
    n = len(actual)
    rho = spearman(predicted, actual) if n > 2 else 0.0
    # Fisher-z interval for Spearman (se ≈ 1.06 / sqrt(n-3)).
    half = 1.96 * 1.06 / math.sqrt(n - 3) if n > 3 else float("inf")
    z = math.atanh(max(min(rho, 0.999), -0.999))
    low, high = (math.tanh(z - half), math.tanh(z + half)) if n > 3 else (-1.0, 1.0)
    mae = sum(abs(a - b) for a, b in zip(predicted, actual)) / n if n else float("inf")
    return {"n": n, "spearman": round(rho, 3), "spearman_95ci": [round(low, 3), round(high, 3)], "mae": round(mae, 1)}


def accepted(calibration):
    cv = (calibration or {}).get("cv", {})
    return (cv.get("n", 0) >= ACCEPT["n"] and cv.get("spearman", 0) >= ACCEPT["spearman"]
            and cv.get("mae", 999) <= ACCEPT["mae"])


def load_calibration(path=None):
    """The calibration only if it passed acceptance; otherwise None (gauntlet falls back)."""
    try:
        calibration = json.loads(Path(path or CALIBRATION).read_text())
    except (OSError, ValueError):
        return None
    return calibration if accepted(calibration) and len(calibration.get("coefficients", [])) == len(FEATURES) + 1 else None


# ---------- cache + commands ----------

def load_cache(path=None):
    path = path or CACHE
    cache = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                row = json.loads(line)
                cache[(row["id"], row["rung"])] = row["answer"]
    return cache


def run_ladder(rows, max_calls=40, batch=10, ask=request_model, cache_path=None):
    """Answer every (anchor, rung) pair not yet cached, at most max_calls model calls.
    Stops at the first failed call (usage limit, timeout) and keeps what is cached."""
    cache_path = cache_path or CACHE
    cache = load_cache(cache_path)
    calls, stopped = 0, None
    for rung in RUNGS:
        todo = [row for row in rows if (row["id"], rung) not in cache]
        for start in range(0, len(todo), batch):
            if calls >= max_calls:
                return {"calls": calls, "stopped": "max calls reached", "remaining": remaining(rows, cache_path)}
            chunk = todo[start:start + batch]
            try:
                raw = ask(ladder_job(rung, chunk), rung_model(rung))
            except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
                stopped = f"{rung}: {str(exc)[:200]}"
                return {"calls": calls, "stopped": stopped, "remaining": remaining(rows, cache_path)}
            calls += 1
            answers = read_answers(raw, len(chunk))
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            with cache_path.open("a", encoding="utf-8") as handle:
                for slot, row in enumerate(chunk, 1):
                    if answers.get(slot):
                        handle.write(json.dumps({"id": row["id"], "rung": rung, "answer": answers[slot]}) + "\n")
    return {"calls": calls, "stopped": stopped, "remaining": remaining(rows, cache_path)}


def remaining(rows, cache_path=None):
    cache = load_cache(cache_path)
    return sum((row["id"], rung) not in cache for row in rows for rung in RUNGS)


def training_rows(rows, cache):
    out = []
    for row in rows:
        if row.get("pct_correct") is None:
            continue
        answers = {rung: cache.get((row["id"], rung)) for rung in RUNGS}
        if all(answers.values()):
            out.append((row["id"], features(row["answer"], answers), row["pct_correct"]))
    return out


def fit(rows, cache):
    data = training_rows(rows, cache)
    if len(data) < len(FEATURES) + 2:
        raise ValueError(f"only {len(data)} anchors have % correct and a full ladder; need {len(FEATURES) + 2}+ to fit")
    calibration = {
        "features": list(FEATURES), "coefficients": [round(c, 4) for c in ridge([(f, p) for _, f, p in data])],
        "cv": cross_validate(data), "accept": ACCEPT, "fitted": date.today().isoformat(),
        "models": {rung: rung_model(rung) for rung in RUNGS},
    }
    calibration["accepted"] = accepted(calibration)
    return calibration


def expert_check(rows, cache):
    """Free 120 is official and fair: the expert rung should get nearly all of it right."""
    graded = [cache.get((row["id"], EXPERT)) == row["answer"] for row in rows
              if row["source"] == "free120" and (row["id"], EXPERT) in cache]
    return {"n": len(graded), "accuracy": round(100 * sum(graded) / len(graded), 1) if graded else None}


MINE = """Below are real board questions that few students answered correctly but that a careful expert solves.
Describe, as a method another question writer can follow, what makes them hard: how the stem hides the deciding
detail, what the most popular wrong answer exploits, and what chain of reasoning reaches the key.
Rules: describe techniques only. No topics, no diseases, no drugs, no numbers, no quotes from the questions.
At most 1,200 characters of plain numbered steps. Return only JSON {"method": "..."}."""


def mine(rows, cache, count=15, ask=request_model, model="claude:opus:high"):
    hard = sorted(
        (row for row in rows if row.get("pct_correct") is not None and cache.get((row["id"], EXPERT)) == row["answer"]),
        key=lambda row: row["pct_correct"])
    if len(hard) < 5:
        raise ValueError(f"only {len(hard)} expert-solvable anchors with % correct; need 5+")
    hard = hard[:count]
    data = {"questions": [{"stem": r["stem"], "options": r["options"], "answer": r["answer"],
                           "pct_correct": r["pct_correct"]} for r in hard]}
    method = parse_object(ask(Job("mine", "miner", MINE, data), model)).get("method")
    if not has_text(method):
        raise ValueError("the miner returned no method")
    return method.strip()[:1200]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    ladder = commands.add_parser("ladder")
    ladder.add_argument("--max-calls", type=int, default=40)
    ladder.add_argument("--batch", type=int, default=10)
    commands.add_parser("fit")
    commands.add_parser("mine")
    args = parser.parse_args(argv)
    rows = bank.load()
    if not rows:
        print(f"No anchors yet. Add some: python3 anchors.py add  (bank: {bank.BANK})")
        return 0
    try:
        if args.command == "ladder":
            result = run_ladder(rows, args.max_calls, args.batch)
            print(json.dumps(result))
            return 2 if result["stopped"] and result["stopped"] != "max calls reached" else 0
        cache = load_cache()
        if args.command == "fit":
            calibration = fit(rows, cache)
            calibration["free120_expert"] = expert_check(rows, cache)
            write_atomic(CALIBRATION, json.dumps(calibration, indent=1) + "\n")
            cv = calibration["cv"]
            verdict = "ACCEPTED: the gauntlet now scores predicted % correct" if calibration["accepted"] else \
                "not accepted: the gauntlet keeps the skimmer/novice score"
            print(f"n={cv['n']} Spearman={cv['spearman']} (95% CI {cv['spearman_95ci']}) MAE={cv['mae']} pts → {verdict}")
            print(f"Free 120 expert accuracy: {calibration['free120_expert']}")
            return 0
        DRAFT.parent.mkdir(parents=True, exist_ok=True)
        write_atomic(DRAFT, mine(rows, cache) + "\n")
        print(f"Draft inspiration written to {DRAFT}. Read it, then paste it into the hub's Inspiration prompts box.")
        return 0
    except ValueError as exc:
        print(f"calibrate: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
