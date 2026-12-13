import contextlib
import os
os.environ["NC_CALIBRATION"] = "/nonexistent/calibration.json"
import tempfile as _tempfile
os.environ["NC_BAR"] = os.path.join(_tempfile.mkdtemp(), "bar.json")  # never the real ratchet  # these tests cover the uncalibrated panel
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import re

import gauntlet
from gauntlet import Candidate, checkpoint, discrimination, evaluate, generator_instruction, main, proposal_text, valid_item
from prompts import BASE, DIMENSIONS, GATES, MEASURED, PANEL_ROLES, PANELS, QUALITY_TARGET


def item(slot, label):
    return {
        "slot": slot, "stem": f"Fixture stem {label} {slot}",
        "columns": [], "options": dict(zip("ABCDE", ("one", "two", "three", "four", "five"))),
        "answer": "A", "explanation": "Fixture key",
        "distractors": {label: "Fixture error" for label in "BCDE"},
    }


def solution(slot, answer="A"):
    return {
        "slot": slot, "answer": answer, "reasoning": "fixture", "runner_up": "fixture", "giveaway": "none",
    }


def panel(solved, skim="B", novice="B", cue="none"):
    """The blind panel's four replies, in PANEL_ROLES order. Shortcut solvers miss on B by default."""
    slots = [row["slot"] for row in solved]
    by_role = {
        "solver": solved,
        "skimmer": [{"slot": n, "answer": skim, "why": "x"} for n in slots],
        "novice": [dict(solution(n), answer=novice) for n in slots],
        "cue": [{"slot": n, "answer": "A", "cue": cue} for n in slots],
    }
    return [{"reviews": by_role[role]} for role in PANEL_ROLES]


def audit(slot, fingerprint):
    return {
        "slot": slot, "gates": dict.fromkeys(GATES, True),
        "dimensions": dict.fromkeys(DIMENSIONS, 3), "evidence": "fixture",
        "repair": "fixture", "fingerprint": fingerprint, "ablated_stem": f"Stripped stem {slot}",
    }


def finish(workflow, audit_reply, stripped="B"):
    """Send the audit, answer the ablation step (the expert misses by default), return evaluate()'s results.
    stripped: one letter for every question, or {slot: letter}."""
    job = workflow.send(audit_reply)
    assert job.role == "ablation", job.role
    reviews = [dict(solution(q["slot"]), answer=stripped.get(q["slot"], "B") if isinstance(stripped, dict) else stripped)
               for q in job.data["questions"]]
    try:
        workflow.send({"reviews": reviews})
    except StopIteration as done:
        return done.value
    raise AssertionError("evaluate did not finish")


class EvaluationTests(unittest.TestCase):
    def test_blinding_and_fixed_denominator(self):
        workflow = evaluate(Candidate("test", "secret strategy"), "test", PANELS[0][:5], 80)
        next(workflow)
        invalid = item(5, "e")
        invalid["columns"] = ["a", "b", "c", "d"]
        jobs = workflow.send({"items": [item(1, "a"), item(2, "b"), item(3, "c"), invalid]})
        self.assertEqual([job.role for job in jobs], list(PANEL_ROLES))
        for job in jobs:
            self.assertNotIn("secret strategy", job.text)
            self.assertNotIn('"answer": "A"', job.text)
            for question in job.data["questions"]:
                want = {"slot", "columns", "options"} | ({"stem"} if job.role != "cue" else set())
                self.assertEqual(set(question), want)
        job = workflow.send(panel([solution(1), solution(2), solution(3, "B")]))
        self.assertEqual(job.role, "auditor")
        second = audit(2, "second")
        second["gates"]["single_best"] = False
        results = finish(workflow, {"reviews": [audit(1, "first"), second, audit(3, "third")]})
        self.assertEqual([row["score"] for row in results], [100, 0, 0, 0, 0])
        self.assertEqual([row["failures"] for row in results], [
            [], ["single_best"], ["independent_solution"],
            ["invalid_or_missing_item"], ["invalid_or_missing_item"],
        ])

    def test_repeated_mechanism_is_rejected_on_holdout(self):
        workflow = evaluate(
            Candidate("one", ""), "holdout", PANELS[-1][:3], 80, {"mechanism:prior fingerprint"},
        )
        next(workflow)
        workflow.send({"items": [item(1, "a"), item(2, "b"), item(3, "c")]})
        workflow.send(panel([solution(1), solution(2), solution(3)]))
        results = finish(workflow, {"reviews": [
            audit(1, "Prior fingerprint"), audit(2, "New fingerprint"), audit(3, "New fingerprint"),
        ]})
        self.assertEqual([row["failures"] for row in results], [
            ["repeated_item"], [], ["repeated_item"],
        ])


def board_row(name, scores, strategy="method"):
    results = [{"score": score, "qualifies": score >= 85, "failures": []} for score in scores]
    return {"candidate": name, "strategy": strategy, "qualifying": sum(r["qualifies"] for r in results),
            "slots": len(scores), "results": results}


class RatchetTests(unittest.TestCase):
    def test_promotion_raises_the_bar_by_at_most_a_step_and_never_lowers_it(self):
        bar = gauntlet.load_bar("/nonexistent/bar.json")
        self.assertEqual(bar["target"], QUALITY_TARGET)
        won = {"holdout": [board_row("r3-blend", [96, 95, 90, 70])], "promoted": True}
        bar = gauntlet.ratchet(bar, won, "run-1", "2026-12-13")
        self.assertEqual(bar["target"], QUALITY_TARGET + gauntlet.RATCHET_STEP)  # median 95, capped at +3
        self.assertEqual(bar["champion"]["strategy"], "method")
        self.assertIs(gauntlet.ratchet(bar, won, "run-1", "2026-12-14"), bar, "same run is not counted twice")
        lost = {"holdout": [board_row("champion", [80, 70])], "promoted": False}
        after = gauntlet.ratchet(bar, lost, "run-2", "2026-12-14")
        self.assertEqual(after["target"], bar["target"])
        self.assertEqual(after["champion"], bar["champion"])
        capped = {**bar, "target": 96}
        self.assertEqual(gauntlet.ratchet(capped, {**won, "holdout": [board_row("x", [100, 100])]}, "run-3", "d")["target"],
                         gauntlet.MAX_BAR)

    def test_champion_competes_and_init_uses_the_bar(self):
        with TemporaryDirectory() as tmp:
            bar_path = Path(tmp) / "bar.json"
            bar_path.write_text(json.dumps({"target": 91, "champion": {"strategy": "Old champion method."}, "history": []}))
            with contextlib.redirect_stdout(StringIO()):
                self.assertEqual(main(["init", str(Path(tmp) / "run"), "--items", "3", "--bar", str(bar_path)]), 0)
            config = json.loads((Path(tmp) / "run" / "config.json").read_text())
            self.assertEqual(config["target"], 91)
            self.assertEqual(config["champion"]["strategy"], "Old champion method.")
            jobs, _ = checkpoint(Path(tmp) / "run")
            self.assertTrue(any("Old champion method." in job.text for job in jobs), "champion generates in round 1")


class AblationTests(unittest.TestCase):
    def start(self):
        workflow = evaluate(Candidate("c", ""), "test", PANELS[0][:2], QUALITY_TARGET)
        next(workflow)
        workflow.send({"items": [item(1, "a"), item(2, "b")]})
        workflow.send(panel([solution(1), solution(2)]))
        return workflow

    def test_still_solvable_without_the_deciding_detail_is_a_shortcut(self):
        results = finish(self.start(), {"reviews": [audit(1, "one"), audit(2, "two")]}, {1: "A", 2: "B"})
        self.assertEqual([r["failures"] for r in results], [["shortcut_path"], []])
        self.assertEqual(results[0]["score"], 0)
        self.assertEqual(results[1]["ablation_answer"], "B")

    def test_expert_sees_only_the_stripped_stem(self):
        workflow = self.start()
        job = workflow.send({"reviews": [audit(1, "one"), audit(2, "two")]})
        self.assertEqual(job.role, "ablation")
        self.assertEqual([q["stem"] for q in job.data["questions"]], ["Stripped stem 1", "Stripped stem 2"])
        self.assertNotIn("Fixture stem", job.text)
        self.assertNotIn('"answer"', job.text.split("Input data")[1])

    def test_missing_or_unchanged_ablation_fails_the_item(self):
        unchanged = audit(2, "two")
        unchanged["ablated_stem"] = item(2, "b")["stem"]  # auditor copied the stem: nothing was removed
        results = finish(self.start(), {"reviews": [audit(1, "one"), unchanged]})
        self.assertEqual([r["failures"] for r in results], [[], ["no_ablation"]])


class PromptTests(unittest.TestCase):
    def test_overlong_rewriter_method_is_refused(self):
        check = "Confirm each wrong option differs by one deciding feature."
        self.assertEqual(proposal_text({"method": "Solve backward from the deciding value. " * 15, "verification": check}), "")
        kept = proposal_text({"method": "Solve backward from the deciding value, then build options.", "verification": check})
        longest = proposal_text({"method": "m" * 450, "verification": "v" * 180})
        # 2700 (was 2500): niche topics name their twist, ~90 chars more over 3 slots (2026-12-12)
        self.assertLess(len(generator_instruction(longest, PANELS[0][:3])), 2700, "Carter's base + longest method + JSON schema")

    def test_generator_text_pastes_into_nc(self):
        text = generator_instruction("", PANELS[0][:3])
        self.assertTrue(BASE.startswith("DIRECTIVE: Generate USMLE Step 1 physiology questions"), "Carter's directive, verbatim")
        self.assertIn("Never name the receptor, channel, hormone, or mechanism", BASE)
        self.assertIn("1. " + PANELS[0][0], text)
        self.assertNotIn("Input data", text)

    def test_score_weights_reward_reasoning_and_lookalikes(self):
        self.assertEqual(sum(DIMENSIONS.values()) + sum(MEASURED.values()), 100)
        self.assertTrue(grade(3, 3, 2, 2)["qualifies"])
        self.assertFalse(grade(2, 2, 3, 3, niche=2)["qualifies"])

    def test_classic_textbook_vignette_fails_however_well_built(self):
        classic = grade(3, 3, 3, 3, niche=1)
        self.assertEqual(classic["failures"], ["textbook_case"])
        self.assertEqual(classic["score"], 0)
        self.assertTrue(grade(3, 3, 3, 3, niche=2)["qualifies"])

    def test_panels_are_niche_twists_not_bare_topics(self):
        # Every topic names a concept plus the situation that breaks its usual rule.
        for topic in (t for panel in PANELS for t in panel):
            self.assertGreaterEqual(len(topic.split()), 7, topic)

    def test_99th_percentile_needs_both_shortcut_solvers_to_miss(self):
        self.assertEqual(grade(3, 3, 3, 3)["score"], 100)                       # both miss on B
        self.assertEqual(grade(3, 3, 3, 3, novice="C")["discrimination"], 2)   # both miss, different traps
        self.assertEqual(grade(3, 3, 3, 3, novice="C")["score"], 90)
        easy = grade(3, 3, 3, 3, skim="A")                                     # skimmer's first impression is right
        self.assertEqual(easy["failures"], ["not_discriminating"])
        self.assertEqual(easy["score"], 0)

    def test_options_alone_leaking_the_key_fails(self):
        self.assertEqual(grade(3, 3, 3, 3, cue="the longest option")["failures"], ["option_cue"])
        self.assertEqual(grade(3, 3, 3, 3, cue="none")["failures"], [])

    def test_discrimination_scale(self):
        key = {"answer": "A"}
        self.assertEqual(discrimination(key, {"skimmer": "A", "novice": "A"}), 0)
        self.assertEqual(discrimination(key, {"skimmer": "A", "novice": "D"}), 1)
        self.assertEqual(discrimination(key, {"skimmer": None, "novice": "D"}), 2)
        self.assertEqual(discrimination(key, {"skimmer": "D", "novice": "D"}), 3)


def grade(reasoning, lookalikes, data, clarity, niche=3, stripped="B", **shortcut):
    workflow = evaluate(Candidate("c", ""), "test", PANELS[0][:1], QUALITY_TARGET)
    next(workflow)
    workflow.send({"items": [item(1, "a")]})
    workflow.send(panel([solution(1)], **shortcut))
    review = audit(1, "x")
    review["dimensions"] = dict(zip(DIMENSIONS, (reasoning, lookalikes, data, clarity, niche)))
    return finish(workflow, {"reviews": [review]}, stripped)[0]


class ClaudeBackendTests(unittest.TestCase):
    def test_claude_role_runs_headless_without_tools_and_retries_bad_json(self):
        calls = []

        class Done:
            def __init__(self, out):
                self.returncode, self.stdout, self.stderr = 0, out, ""

        def fake_run(command, **kw):
            calls.append((command, kw["input"]))
            return Done("not json" if len(calls) == 1 else '```json\n{"reviews": []}\n```')

        job = gauntlet.Job("x-audit", "auditor", "Grade these", {"questions_with_key": []})
        with patch("gauntlet.subprocess.run", fake_run):
            out = gauntlet.request_model(job, "claude:opus:high")
        self.assertIn('"reviews"', out)
        self.assertEqual(len(calls), 2)
        command = calls[0][0]
        for flag in ("-p", "--tools", "--setting-sources", "--no-session-persistence"):
            self.assertIn(flag, command)
        self.assertEqual(command[command.index("--model") + 1], "opus")
        self.assertEqual(command[command.index("--effort") + 1], "high")
        self.assertEqual(command[command.index("--tools") + 1], "")
        self.assertIn("Grade these", calls[0][1])

    def test_empty_generator_set_is_retried_then_stops_the_run(self):
        class Done:
            returncode, stderr = 0, ""
            stdout = '{"items": [], "error": "stopped by a safety classifier"}'
        job = gauntlet.Job("g", "generator", "Write", {})
        with patch("gauntlet.subprocess.run", lambda *a, **k: Done()):
            with self.assertRaises(ValueError) as caught:
                gauntlet.request_model(job, "claude:sonnet")
        self.assertIn("safety classifier", str(caught.exception))


class TournamentTests(unittest.TestCase):
    def test_resumed_run_regenerates_and_keeps_holdout_out_of_selection(self):
        observed, inspirations = [], []

        def fake_model(job, model):
            observed.append(job.name)
            if job.role == "generator":
                topic_slots = [
                    {"slot": int(n), "topic": t} for n, t in re.findall(r"^(\d+)\. (.+)$", job.text, re.M)
                ]
                if job.name.startswith("holdout"):
                    self.assertEqual([slot["topic"] for slot in topic_slots], list(PANELS[-1][:3]))
                if job.name == "holdout-baseline-generate":
                    return json.dumps({"items": []})
                payload = {"items": [item(slot["slot"], job.name) for slot in topic_slots]}
            elif job.role in ("solver", "novice"):
                answer = "A" if job.role == "solver" else "B"
                payload = {"reviews": [solution(q["slot"], answer) for q in job.data["questions"]]}
            elif job.role == "skimmer":
                payload = {"reviews": [{"slot": q["slot"], "answer": "B", "why": "x"} for q in job.data["questions"]]}
            elif job.role == "cue":
                payload = {"reviews": [{"slot": q["slot"], "answer": "C", "cue": "none"} for q in job.data["questions"]]}
            elif job.role == "ablation":
                payload = {"reviews": [dict(solution(q["slot"]), answer="B") for q in job.data["questions"]]}
            elif job.role == "auditor":
                payload = {"reviews": [
                    audit(q["slot"], q["stem"]) for q in job.data["questions_with_key"]
                ]}
            else:
                self.assertNotIn(PANELS[-1][0], job.text)
                inspirations.append(job.data.get("inspiration"))
                payload = dict(repair="Repair the check.", mutate="Mutate the method.", blend="Blend the checks.")
            return json.dumps(payload)

        with TemporaryDirectory() as tmp:
            directory = Path(tmp) / "run"
            env = {f"NC_{role.upper()}_MODEL": "test" for role in gauntlet.ROLES}
            with contextlib.redirect_stdout(StringIO()), contextlib.redirect_stderr(StringIO()):
                muse = Path(tmp) / "costanzo-hardest.txt"
                muse.write_text("Hide the mechanism; make the student derive it.\n", encoding="utf-8")
                self.assertEqual(main(["init", str(directory), "--items", "3", "--inspiration", str(muse)]), 0)
                pending = (directory / "pending-prompt.txt").read_text()
                bad_response = directory / "wrong.txt"
                bad_response.write_text("{}", encoding="utf-8")
                self.assertEqual(main(["submit", str(directory), "stale", str(bad_response)]), 1)
                self.assertEqual((directory / "pending-prompt.txt").read_text(), pending)
                with patch.dict("os.environ", {}, clear=True):
                    self.assertEqual(main(["run", str(directory)]), 0)
                    self.assertEqual((directory / "pending-prompt.txt").read_text(), pending)
                jobs, _ = checkpoint(directory)
                self.assertEqual(len(jobs), 4, "all four seed generators are pending together")
                job = jobs[0]
                for other in jobs[1:]:
                    (directory / "responses" / f"{other.token}.txt").write_text(fake_model(other, "test"))
                response = directory / "neuralconsult-response.txt"
                response.write_text(fake_model(job, "test"), encoding="utf-8")
                self.assertEqual(main(["submit", str(directory), job.token, str(response)]), 0)
                self.assertEqual({job.role for job in checkpoint(directory)[0]}, set(PANEL_ROLES))
                with patch.dict("os.environ", env, clear=True), patch("gauntlet.request_model", fake_model):
                    self.assertEqual(main(["run", str(directory)]), 0)
                    job_count = len(observed)
                    self.assertEqual(main(["run", str(directory)]), 0)
                    self.assertEqual(len(observed), job_count)
            report = json.loads((directory / "report.json").read_text())
            self.assertTrue(report["qualified_winner"])
            self.assertNotEqual(report["leader"], "baseline")
            self.assertEqual(len(report["development"]), 3)
            self.assertIn("round-2-r2-mutate-generate", observed)
            # Carter's pasted prompt reaches every rework step as the rewriter's main source.
            self.assertTrue(inspirations)
            for sent in inspirations:
                self.assertEqual(sent, [{"label": "costanzo-hardest", "text": "Hide the mechanism; make the student derive it."}])
            self.assertIn("round-3-r3-blend-generate", observed)
            self.assertFalse((directory / "pending-prompt.txt").exists())
            practice = json.loads((directory / "practice.json").read_text())
            self.assertEqual(len(practice["items"]), 3)
            self.assertNotIn("answer", practice["items"][0])
            solutions = json.loads((directory / "solutions.json").read_text())
            self.assertEqual(solutions["solutions"][0]["answer"], "A")


if __name__ == "__main__":
    unittest.main()


class TableTests(unittest.TestCase):
    def table(self, columns, rows):
        question = item(1, "t")
        question["columns"], question["options"] = columns, dict(zip("ABCDE", rows))
        return valid_item(question)

    def test_four_arrow_columns_still_work_with_spaces_or_pipes(self):
        self.assertTrue(self.table(["GFR", "RPF", "FF", "Pc"], ["↑ ↓ ↔ ↑", "↓ ↓ ↑ ↔", "↔ ↔ ↔ ↔", "↑ ↑ ↑ ↑", "↓ | ↑ | ↓ | ↓"]))

    def test_three_columns_with_double_arrows_words_and_numbers(self):
        self.assertTrue(self.table(["pH", "PCO2", "HCO3"], [
            "7.32 | ↓ | No change", "7.48 | ↑↑ | ↓", "↔ | ↑ | ↑", "Normal | ↓↓ | ↓", "7.20 | ↑ | ↔"]))
        self.assertTrue(self.table(["Renin", "Aldosterone"], ["↑↑ ↑", "↓ ↓", "↔ ↑", "↑ ↓", "↓ ↑"]))

    def test_rows_must_match_the_headings(self):
        self.assertFalse(self.table(["pH", "PCO2", "HCO3"], ["↑ ↓", "↑ ↓ ↔", "↔ ↔ ↔", "↑ ↑ ↑", "↓ ↓ ↓"]))
        self.assertFalse(self.table(["pH"], ["↑", "↓", "↔", "↑↑", "↓↓"]))       # one column is not a table
        self.assertFalse(self.table(["pH", "pH"], ["↑ ↓", "↓ ↑", "↔ ↔", "↑ ↑", "↓ ↓"]))  # repeated heading
        self.assertFalse(self.table(["A", "B"], ["statement prose with no cells", "↓ ↑", "↔ ↔", "↑ ↑", "↓ ↓"]))
