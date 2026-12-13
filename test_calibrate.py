import json
import os
import random
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ["NC_CALIBRATION"] = "/nonexistent/calibration.json"
import tempfile as _tempfile
os.environ["NC_BAR"] = os.path.join(_tempfile.mkdtemp(), "bar.json")  # never the real ratchet

import anchors
import calibrate
import gauntlet
from gauntlet import Candidate, evaluate
from prompts import PANELS, QUALITY_TARGET

PASTE = """A 54-year-old man with long-standing COPD is admitted after a seizure. Arterial blood gas shows
a pH that is lower than expected for his baseline. Which of the following best explains the finding?
A. Acute respiratory acidosis superimposed on compensated chronic respiratory acidosis
B. Metabolic alkalosis from diuretic use
C. Primary respiratory alkalosis
D. Lactic acidosis with appropriate respiratory compensation
E. Normal anion gap metabolic acidosis
Correct answer: D
23% of users answered this correctly
"""


class AnchorTests(unittest.TestCase):
    def test_bootcamp_paste_becomes_an_anchor(self):
        row = anchors.parse_block(PASTE)
        self.assertEqual(row["answer"], "D")
        self.assertEqual(row["pct_correct"], 23.0)
        self.assertEqual(sorted(row["options"]), list("ABCDE"))
        self.assertTrue(row["stem"].startswith("A 54-year-old man"))
        self.assertNotIn("Correct answer", row["stem"])

    def test_incomplete_pastes_are_refused_with_the_reason(self):
        with self.assertRaisesRegex(ValueError, "answered correctly"):
            anchors.parse_block(PASTE.replace("23% of users answered this correctly", ""))
        with self.assertRaisesRegex(ValueError, "correct-answer letter"):
            anchors.parse_block(PASTE.replace("Correct answer: D", ""))
        with self.assertRaisesRegex(ValueError, "lettered options"):
            anchors.parse_block("\n".join(l for l in PASTE.splitlines() if not l.startswith(("C.", "D.", "E."))))
        # Free 120 has no % correct, and that's fine for its source.
        self.assertIsNone(anchors.parse_block(PASTE.replace("23% of users answered this correctly", ""), "free120")["pct_correct"])

    def test_add_skips_duplicates_and_reports_bad_blocks(self):
        with tempfile.TemporaryDirectory() as tmp:
            bank = Path(tmp) / "anchors.jsonl"
            added, problems = anchors.add(PASTE + "\n---\n" + PASTE + "\n---\nnot a question", "bootcamp", path=bank)
            self.assertEqual(len(added), 1)
            self.assertEqual(len(problems), 2)
            self.assertEqual(len(anchors.load(bank)), 1)


def synthetic(n, coefficients, seed=7):
    rng = random.Random(seed)
    rows = []
    for i in range(n):
        f = {name: float(rng.random() < 0.5) for name in calibrate.FEATURES}
        f["attractor"] = rng.choice([0, 0.4, 0.6, 0.8])
        rows.append((f"id{i:04d}", f, calibrate.predict(coefficients, f)))
    return rows


TRUE = [-1.5, 0.4, 0.6, 0.5, 0.7, 0.3, -1.2, 0.8]  # intercept + 7 features


class RegressionTests(unittest.TestCase):
    def test_ridge_recovers_known_coefficients(self):
        rows = synthetic(300, TRUE)
        fitted = calibrate.ridge([(f, p) for _, f, p in rows], ridge=0.0)
        for got, want in zip(fitted, TRUE):
            self.assertAlmostEqual(got, want, delta=0.08)

    def test_cv_and_acceptance_need_signal_and_enough_items(self):
        good = calibrate.cross_validate(synthetic(150, TRUE))
        self.assertGreater(good["spearman"], 0.9)
        self.assertTrue(calibrate.accepted({"cv": good}))
        self.assertFalse(calibrate.accepted({"cv": {**good, "n": 60}}), "too few anchors")
        rng = random.Random(3)
        noise = [(i, f, rng.uniform(5, 95)) for i, f, _ in synthetic(150, TRUE)]
        self.assertFalse(calibrate.accepted({"cv": calibrate.cross_validate(noise)}), "features unrelated to % correct")

    def test_unaccepted_or_missing_calibration_is_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "c.json"
            self.assertIsNone(calibrate.load_calibration(path))
            path.write_text(json.dumps({"coefficients": TRUE, "cv": {"n": 150, "spearman": 0.3, "mae": 20}}))
            self.assertIsNone(calibrate.load_calibration(path))
            path.write_text(json.dumps({"coefficients": TRUE, "cv": {"n": 150, "spearman": 0.6, "mae": 12}}))
            self.assertEqual(calibrate.load_calibration(path)["coefficients"], TRUE)

    def test_features_mark_a_shared_trap(self):
        f = calibrate.features("A", {"r1": "C", "r2": "C", "r3": "C", "r4": "A", "r5": "A", "cue": "B"})
        self.assertEqual([f[r] for r in ("r1", "r2", "r3", "r4", "r5")], [0, 0, 0, 1, 1])
        self.assertAlmostEqual(f["attractor"], 0.6)
        self.assertEqual(f["cue"], 0)


def bank_rows(n):
    return [{"id": f"a{i}", "stem": f"stem {i}", "options": dict(zip("ABCDE", "vwxyz")), "answer": "A",
             "pct_correct": 10.0 + i, "source": "bootcamp"} for i in range(n)]


class LadderTests(unittest.TestCase):
    def test_cache_prevents_repeat_calls_and_a_failure_keeps_progress(self):
        calls, failures = [], ["usage limit reached"]

        def ask(job, model):
            calls.append((job.role, model))
            if len(calls) == 4 and failures:
                raise ValueError(failures.pop())
            n = len(job.data["questions"])
            return json.dumps({"reviews": [{"slot": s, "answer": "A"} for s in range(1, n + 1)]})

        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / "cache.jsonl"
            rows = bank_rows(5)
            first = calibrate.run_ladder(rows, max_calls=40, batch=5, ask=ask, cache_path=cache)
            self.assertIn("usage limit", first["stopped"])
            self.assertEqual(first["calls"], 3)
            self.assertEqual(first["remaining"], 5 * (len(calibrate.RUNGS) - 3))
            self.assertEqual(calls[0], ("ladder_r1", "claude:haiku"))
            calls.clear()
            second = calibrate.run_ladder(rows, max_calls=40, batch=5, ask=ask, cache_path=cache)
            self.assertEqual(second["remaining"], 0)
            self.assertEqual(second["calls"], len(calibrate.RUNGS) - 3, "cached rungs are not asked again")
            # the options-only rung never sees the stem
            self.assertTrue(all("stem" not in q for q in calibrate.ladder_job("cue", rows).data["questions"]))

    def test_mine_sends_only_expert_solved_items_hardest_first(self):
        rows = bank_rows(12)
        cache = {(r["id"], "r5"): ("A" if i % 2 == 0 else "B") for i, r in enumerate(rows)}
        seen = {}

        def ask(job, model):
            seen.update(job.data)
            return json.dumps({"method": "1. Hide the deciding detail in a normal-looking value."})

        method = calibrate.mine(rows, cache, count=3, ask=ask)
        self.assertTrue(method.startswith("1."))
        self.assertEqual([q["stem"] for q in seen["questions"]], ["stem 0", "stem 2", "stem 4"])


def run_calibrated(answers_by_rung, key="A", niche=3):
    """Drive evaluate() through one slot with an accepted calibration and a given ladder pattern."""
    from test_gauntlet import audit, finish, item
    calibration = {"coefficients": TRUE, "cv": {"n": 150, "spearman": 0.7, "mae": 10}}
    with patch("gauntlet.current_calibration", return_value=calibration):
        workflow = evaluate(Candidate("c", ""), "test", PANELS[0][:1], QUALITY_TARGET)
        next(workflow)
        jobs = workflow.send({"items": [item(1, "a")]})
        roles = [job.role for job in jobs]
        replies = []
        for job in jobs:
            rung = job.role.removeprefix("ladder_")
            review = {"slot": 1, "answer": answers_by_rung[rung], "reasoning": "r", "runner_up": "u",
                      "giveaway": "none", "why": "w", "cue": "none"}
            replies.append({"reviews": [review]})
        workflow.send(replies)
        review = audit(1, "x")
        review["dimensions"]["niche"] = niche
        return roles, finish(workflow, {"reviews": [review]})[0]


class CalibratedGauntletTests(unittest.TestCase):
    def test_ladder_replaces_panel_and_hard_items_score_by_predicted_pct(self):
        roles, hard = run_calibrated({"r1": "B", "r2": "B", "r3": "B", "r4": "C", "r5": "A", "cue": "D"})
        self.assertEqual(roles, [f"ladder_{r}" for r in calibrate.RUNGS])
        self.assertEqual(hard["failures"], [])
        self.assertLessEqual(hard["predicted_pct"], 35)
        self.assertGreaterEqual(hard["discrimination"], 2)

    def test_every_rung_right_is_too_easy(self):
        _, easy = run_calibrated({r: "A" for r in calibrate.RUNGS})
        self.assertGreater(easy["predicted_pct"], 35)
        self.assertEqual(easy["failures"], ["too_easy"])
        self.assertEqual(easy["score"], 0)

    def test_expert_rung_must_still_match_the_key(self):
        _, unfair = run_calibrated({"r1": "B", "r2": "B", "r3": "B", "r4": "B", "r5": "B", "cue": "D"})
        self.assertIn("independent_solution", unfair["failures"])

    def test_ladder_roles_run_on_default_models(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(gauntlet.role_model("ladder_r5"), "claude:opus:high")
            self.assertIsNone(gauntlet.role_model("auditor"))


if __name__ == "__main__":
    unittest.main()
