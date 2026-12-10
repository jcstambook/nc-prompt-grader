# NeuralConsult Prompt Gauntlet

Run a prompt tournament to produce original, tightly discriminating USMLE Step 1 physiology questions. The hard constraints are modeled on the structure of demanding Costanzo BRS exercises. Prompts earn points from the questions they produce.

## Use the hosted app

Open [Prompt Gauntlet in Via Hesed](https://via-hesed.org/#nc-prompt-grader) to start or resume a run, paste responses, inspect the leaderboard, and import aggregate student outcomes. The browser source lives in `hub/`. The private Via Hesed repository hosts the worker, student calibration, and scheduled runner.

## Run with NeuralConsult

Requires Python 3.10+ and a NeuralConsult generation interface that accepts custom instructions. Clone this repository and run:

```sh
python3 gauntlet.py init runs/physiology
```

1. Open the printed `pending-prompt.txt`. For a **generator** job, paste it into NeuralConsult. Use the same generation settings and a fresh session for each candidate. Copy the full response, including the answer key and explanations, into a text file.
2. For **solver**, **auditor**, and **rewriter** jobs, paste the pending prompt into a fresh model conversation with the corresponding role. The solver sees only the stem and options. Copy the response to a text file.
3. Run the exact `submit` command printed for that job, substituting the run directory and response path. Each submit advances the tournament. Run `python3 gauntlet.py step runs/physiology` to recover the pending prompt after closing the terminal. Keep one process per run directory. Create a fresh run when changing models or generation settings.

The generator and judges are asked to return JSON. An outer JSON code fence is accepted. A missing or unusable item consumes its slot and earns zero. A malformed judge response can also zero the relevant items, so confirm that the judge returned the requested JSON before submitting it. Responses are retained locally in the run directory.

For a shorter pilot with the same selection rules, use `--rounds 0 --items 3`. The default runs two rework rounds with six slots per candidate; a full manual run can need up to 53 prompts.

## Automate any role with a compatible endpoint

`run` automates configured roles and pauses at the next role that has no model configured. With the generator unset, generation still happens in NeuralConsult through the manual workflow. After each manual submit, run the automation again to advance through the configured roles.

```sh
export NC_API_KEY=...
export NC_SOLVER_MODEL=...
export NC_AUDITOR_MODEL=...
export NC_REWRITER_MODEL=...
python3 gauntlet.py run runs/physiology
```

The default URL is `https://api.openai.com/v1`. To use another OpenAI-compatible chat completions endpoint, supply `NC_BASE_URL` (the API root whose `/chat/completions` route will receive requests). Each role supports its own `NC_<ROLE>_BASE_URL`, `NC_<ROLE>_API_KEY`, and `NC_<ROLE>_MODEL`. Set `NC_GENERATOR_MODEL` only when you intend to use that endpoint for generation. The manual bridge requires no NeuralConsult API or browser automation. Use a solver and auditor with strong physiology reasoning, preferably from different model families. A failed API call leaves the job pending and can be retried with `run`.

## What the gauntlet rewards

- Four starting prompts share the same invariant question contract. Three try different construction methods in addition to the baseline.
- Each round generates questions for a matched topic panel. The blind solver checks whether removing the chronic perturbation, removing the acute perturbation, or changing one decisive detail changes the endpoint, and looks for alternative keys and shortcuts. A separate auditor checks the learner-facing question, worked key, distractors, and blind response.
- Wrong or ambiguous physiology, a removable perturbation, dispensable arithmetic or mechanism, no decisive detail flip, a missing timing comparator, ineffective distractors, and shortcuts are hard failures. Valid items score on detail discrimination (30%), integration (25%), distractor closeness (25%), lock depth (15%), and economy (5%).
- The two leading strategies advance. The rewriter sees their failure patterns and proposes a repair, a different generation procedure, and a blend of the parents. Each new strategy has to generate a fresh set under the same contract. The final two compete on a held-out topic panel alongside the baseline. Reused stems and matching audited mechanism fingerprints from development are rejected in the holdout.
- The leaderboard prioritizes the number of questions meeting the target, then the lower quartile, average and validity count across all assigned slots. The default target of 99/100 requires the highest rating on all five dimensions. A candidate qualifies as the winner when at least 80% of its holdout slots reach the target. The report still names the leader if the field falls short.

The 99/100 rubric threshold measures structural question quality. The separate 99th-percentile student difficulty goal uses observed first-attempt miss rates compared with a reference bank. The hosted app reports both measures.

## Outputs

- `leader-prompt.txt` is the winning or highest-ranked prompt, ready for new topic slots.
- `practice.json` holds the leader’s holdout questions that reached the target, with learner-facing fields only.
- `solutions.json` contains their keyed letters, worked explanations, and distractor rationales.
- `report.json` includes round-by-round rankings, strategy lineage, gates, scores, and judge evidence.

Test the checkpoint, scoring, blinding, and holdout logic with `python3 -m unittest -v`.
