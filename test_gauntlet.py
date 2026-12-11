import contextlib
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import re

from gauntlet import Candidate, checkpoint, evaluate, generator_instruction, main, proposal_text
from prompts import BASE, DIMENSIONS, GATES, PANELS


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


def audit(slot, fingerprint):
    return {
        "slot": slot, "gates": dict.fromkeys(GATES, True),
        "dimensions": dict.fromkeys(DIMENSIONS, 3), "evidence": "fixture",
        "repair": "fixture", "fingerprint": fingerprint,
    }


class EvaluationTests(unittest.TestCase):
    def test_blinding_and_fixed_denominator(self):
        workflow = evaluate(Candidate("test", "secret strategy"), "test", PANELS[0][:5], 80)
        next(workflow)
        invalid = item(5, "e")
        invalid["columns"] = ["a", "b", "c", "d"]
        job = workflow.send({"items": [item(1, "a"), item(2, "b"), item(3, "c"), invalid]})
        self.assertEqual(job.role, "solver")
        for question in job.data["questions"]:
            self.assertEqual(set(question), {"slot", "stem", "columns", "options"})
        self.assertNotIn("secret strategy", job.text)
        job = workflow.send({"reviews": [solution(1), solution(2), solution(3, "B")]})
        self.assertEqual(job.role, "auditor")
        second = audit(2, "second")
        second["gates"]["single_best"] = False
        with self.assertRaises(StopIteration) as done:
            workflow.send({"reviews": [audit(1, "first"), second, audit(3, "third")]})
        results = done.exception.value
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
        workflow.send({"reviews": [solution(1), solution(2), solution(3)]})
        with self.assertRaises(StopIteration) as done:
            workflow.send({"reviews": [
                audit(1, "Prior fingerprint"), audit(2, "New fingerprint"), audit(3, "New fingerprint"),
            ]})
        self.assertEqual([row["failures"] for row in done.exception.value], [
            ["repeated_item"], [], ["repeated_item"],
        ])


class PromptTests(unittest.TestCase):
    def test_overlong_rewriter_method_is_refused(self):
        check = "Confirm each wrong option differs by one deciding feature."
        self.assertEqual(proposal_text({"method": "Solve backward from the deciding value. " * 15, "verification": check}), "")
        kept = proposal_text({"method": "Solve backward from the deciding value, then build options.", "verification": check})
        longest = proposal_text({"method": "m" * 450, "verification": "v" * 180})
        self.assertLess(len(generator_instruction(longest, PANELS[0][:3])), 2500, "Carter's base + longest method + JSON schema")

    def test_generator_text_pastes_into_nc(self):
        text = generator_instruction("", PANELS[0][:3])
        self.assertTrue(BASE.startswith("DIRECTIVE: Generate USMLE Step 1 physiology questions"), "Carter's directive, verbatim")
        self.assertIn("Never name the receptor, channel, hormone, or mechanism", BASE)
        self.assertIn("1. " + PANELS[0][0], text)
        self.assertNotIn("Input data", text)

    def test_score_weights_reward_reasoning_and_lookalikes(self):
        def grade(reasoning, lookalikes, data, clarity):
            workflow = evaluate(Candidate("c", ""), "test", PANELS[0][:1], 80)
            next(workflow)
            workflow.send({"items": [item(1, "a")]})
            workflow.send({"reviews": [solution(1)]})
            review = audit(1, "x")
            review["dimensions"] = dict(zip(DIMENSIONS, (reasoning, lookalikes, data, clarity)))
            with self.assertRaises(StopIteration) as done:
                workflow.send({"reviews": [review]})
            return done.exception.value[0]
        self.assertTrue(grade(3, 3, 2, 2)["qualifies"])
        self.assertFalse(grade(2, 2, 3, 3)["qualifies"])


class TournamentTests(unittest.TestCase):
    def test_resumed_run_regenerates_and_keeps_holdout_out_of_selection(self):
        observed = []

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
            elif job.role == "solver":
                payload = {"reviews": [solution(q["slot"]) for q in job.data["questions"]]}
            elif job.role == "auditor":
                payload = {"reviews": [
                    audit(q["slot"], q["stem"]) for q in job.data["questions_with_key"]
                ]}
            else:
                self.assertNotIn(PANELS[-1][0], job.text)
                payload = dict(repair="Repair the check.", mutate="Mutate the method.", blend="Blend the checks.")
            return json.dumps(payload)

        with TemporaryDirectory() as tmp:
            directory = Path(tmp) / "run"
            env = {f"NC_{role}_MODEL": "test" for role in ("GENERATOR", "SOLVER", "AUDITOR", "REWRITER")}
            with contextlib.redirect_stdout(StringIO()), contextlib.redirect_stderr(StringIO()):
                self.assertEqual(main(["init", str(directory), "--items", "3"]), 0)
                pending = (directory / "pending-prompt.txt").read_text()
                bad_response = directory / "wrong.txt"
                bad_response.write_text("{}", encoding="utf-8")
                self.assertEqual(main(["submit", str(directory), "stale", str(bad_response)]), 1)
                self.assertEqual((directory / "pending-prompt.txt").read_text(), pending)
                with patch.dict("os.environ", {}, clear=True):
                    self.assertEqual(main(["run", str(directory)]), 0)
                    self.assertEqual((directory / "pending-prompt.txt").read_text(), pending)
                job, _ = checkpoint(directory)
                response = directory / "neuralconsult-response.txt"
                response.write_text(fake_model(job, "test"), encoding="utf-8")
                self.assertEqual(main(["submit", str(directory), job.token, str(response)]), 0)
                self.assertEqual(checkpoint(directory)[0].role, "solver")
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
            self.assertIn("round-3-r3-blend-generate", observed)
            self.assertFalse((directory / "pending-prompt.txt").exists())
            practice = json.loads((directory / "practice.json").read_text())
            self.assertEqual(len(practice["items"]), 3)
            self.assertNotIn("answer", practice["items"][0])
            solutions = json.loads((directory / "solutions.json").read_text())
            self.assertEqual(solutions["solutions"][0]["answer"], "A")


if __name__ == "__main__":
    unittest.main()
