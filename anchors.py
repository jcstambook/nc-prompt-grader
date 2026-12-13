"""Anchor bank: real board-style questions with a known share of students answering correctly.

Local only (anchors/ is gitignored): Bootcamp items are copyrighted and stay on this Mac. They are never
committed, published, or sent to a hosted model. Only calibration.json (coefficients + CV stats) leaves the folder.

  python3 anchors.py add [--source bootcamp|free120|medqa] [--system renal] [FILE|-]   # default: clipboard
  python3 anchors.py list
  python3 anchors.py stats

A paste can hold several questions separated by a line of three or more dashes. Each needs the stem,
lettered options ("A. ..." or "A) ..."), the key ("Correct answer: C") and, for Bootcamp, the
"% answered correctly" figure.
"""
import argparse
import hashlib
import json
import re
import subprocess
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent / "anchors"
BANK = ROOT / "anchors.jsonl"
SOURCES = ("bootcamp", "free120", "medqa")
NEEDS_PCT = {"bootcamp"}

OPTION = re.compile(r"^\s*\(?([A-J])[.)]\s+(.+?)\s*$")
ANSWER = re.compile(r"\b(?:correct\s+answer|answer)\s*(?:is|:)?\s*\(?([A-J])\b(?!\s*%)", re.I)
PCT = re.compile(
    r"(\d{1,3}(?:\.\d+)?)\s*%\s*(?:of\s+)?(?:\w+\s+){0,3}?(?:answered|got|chose|were)?\s*(?:this\s+)?correct"
    r"|correct(?:ly)?\s*[:\-]?\s*(\d{1,3}(?:\.\d+)?)\s*%", re.I)


def item_id(stem, options):
    raw = json.dumps([" ".join(stem.split()).casefold(), sorted(" ".join(o.split()).casefold() for o in options.values())])
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def parse_block(text, source="bootcamp"):
    """One pasted question → anchor row, or raise ValueError naming what is missing."""
    options, stem_lines, extra = {}, [], []
    current = None
    for line in text.splitlines():
        match = OPTION.match(line)
        if match and (match.group(1) not in options) and (not options or ord(match.group(1)) == ord(max(options)) + 1):
            current = match.group(1)
            options[current] = match.group(2)
        elif ANSWER.search(line) or PCT.search(line):
            extra.append(line)
            current = None
        elif not options:
            stem_lines.append(line)
        elif current and line.strip() and not line.strip().endswith(":"):
            # wrapped option text (only right after an option line)
            options[current] += " " + line.strip()
        else:
            extra.append(line)
            current = None
    stem = " ".join(" ".join(stem_lines).split())
    tail = "\n".join(extra)
    answer = ANSWER.search(tail)
    pct = PCT.search(tail)
    if len(stem) < 40:
        raise ValueError("no question stem found (need the text before option A)")
    if len(options) < 4 or "A" not in options:
        raise ValueError(f"found {len(options)} lettered options; need at least 4 starting at A")
    if not answer or answer.group(1).upper() not in options:
        raise ValueError("no correct-answer letter found (add a line like 'Correct answer: C')")
    value = pct and float(pct.group(1) or pct.group(2))
    if source in NEEDS_PCT and (value is None or not 0 <= value <= 100):
        raise ValueError("no '% answered correctly' figure found")
    return {
        "id": item_id(stem, options), "stem": stem, "options": options, "columns": [],
        "answer": answer.group(1).upper(), "pct_correct": value, "source": source,
        "captured": date.today().isoformat(),
    }


def split_blocks(text):
    return [block for block in re.split(r"^\s*-{3,}\s*$", text, flags=re.M) if block.strip()]


def load(path=BANK):
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def add(text, source, system=None, path=BANK):
    have = {row["id"] for row in load(path)}
    added, problems = [], []
    for number, block in enumerate(split_blocks(text), 1):
        try:
            row = parse_block(block, source)
        except ValueError as exc:
            problems.append(f"question {number}: {exc}")
            continue
        if system:
            row["system"] = system
        if row["id"] in have:
            problems.append(f"question {number}: already in the bank")
            continue
        have.add(row["id"])
        added.append(row)
    if added:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            for row in added:
                handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    return added, problems


def stats(rows):
    timed = [row["pct_correct"] for row in rows if row.get("pct_correct") is not None]
    bands = {"<20%": 0, "20-39%": 0, "40-59%": 0, "60-79%": 0, "80%+": 0}
    for value in timed:
        key = "<20%" if value < 20 else "20-39%" if value < 40 else "40-59%" if value < 60 else "60-79%" if value < 80 else "80%+"
        bands[key] += 1
    by_source = {}
    for row in rows:
        by_source[row["source"]] = by_source.get(row["source"], 0) + 1
    return {"total": len(rows), "with_pct": len(timed), "by_source": by_source, "pct_bands": bands,
            "ready_to_fit": len(timed) >= 120 and bands["<20%"] + bands["20-39%"] >= 30}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    put = commands.add_parser("add")
    put.add_argument("file", nargs="?", help="a text file, '-' for stdin; default is the clipboard")
    put.add_argument("--source", choices=SOURCES, default="bootcamp")
    put.add_argument("--system", help="organ system tag, e.g. renal")
    commands.add_parser("list")
    commands.add_parser("stats")
    args = parser.parse_args(argv)
    if args.command == "add":
        if args.file == "-":
            text = sys.stdin.read()
        elif args.file:
            text = Path(args.file).read_text(encoding="utf-8")
        else:
            text = subprocess.run(["pbpaste"], capture_output=True, text=True).stdout
        added, problems = add(text, args.source, args.system)
        for row in added:
            pct = "" if row["pct_correct"] is None else f" · {row['pct_correct']:g}% correct"
            print(f"added {row['id']} · key {row['answer']}{pct} · {row['stem'][:70]}…")
        for problem in problems:
            print("skipped " + problem, file=sys.stderr)
        print(json.dumps(stats(load()), indent=1))
        return 0 if added or not problems else 1
    rows = load()
    if args.command == "list":
        for row in rows:
            pct = "  —" if row.get("pct_correct") is None else f"{row['pct_correct']:3g}%"
            print(f"{row['id']}  {pct}  {row['source']:<8} {row['stem'][:80]}")
    else:
        print(json.dumps(stats(rows), indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
