# NeuralConsult Prompt Gauntlet

Run a prompt tournament to find the NeuralConsult prompt that writes the best hard-but-fair USMLE Step 1 physiology questions. Prompts earn points from the questions they produce.

## Use the hosted app

Open [Prompt Gauntlet in Via Hesed](https://via-hesed.org/#nc-prompt-grader) to start or resume a run, paste responses, inspect the leaderboard, and import aggregate student outcomes. The browser source lives in `hub/`. The private Via Hesed repository hosts the worker, student calibration, and scheduled runner.

## Run with NeuralConsult

Requires Python 3.10+ and a NeuralConsult generation interface that accepts custom instructions. Clone this repository and run:

```sh
python3 gauntlet.py init runs/physiology
```

1. Open the printed `pending-prompt.txt`. For a **generator** job, paste it into NeuralConsult. Use the same generation settings and a fresh session for each candidate. Finish the set, then use NC Keys → **Export question set** → **Download JSON** and submit that file.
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

- The generator prompt (`BASE` in `prompts.py`) is a short, plain-language customization note: raw values, one change, 2–3 linked steps, five parallel options with two look-alikes, one defensible answer. In NeuralConsult mode it pastes straight into Customization Notes, with the topics as a numbered list; model generators also get the JSON schema.
- A blind solver sees only stems and options and returns its answer, reasoning, the runner-up and any giveaway. Its answer must match the key.
- An auditor checks three pass/fail gates (`correct`, `single_best`, `fair`) and scores four dimensions 0–3: reasoning steps (35%), look-alike options (35%), data interpretation (15%), clarity (15%). A question passes at 80/100, so it needs top marks on reasoning or look-alikes plus solid scores elsewhere.
- The two leading strategies advance; the rewriter proposes a repair, a mutation and a blend (≤400-character method plus one check). The finalists compete on a held-out panel, and repeated stems or concepts from development are rejected there.
- Ranking: passing questions, then lower quartile, mean and validity. A winner needs at least 60% of holdout slots passing.

## Outputs

- `leader-prompt.txt` is the winning or highest-ranked prompt, ready for new topic slots.
- `practice.json` holds the leader’s holdout questions that reached the target, with learner-facing fields only.
- `solutions.json` contains their keyed letters, worked explanations, and distractor rationales.
- `report.json` includes round-by-round rankings, strategy lineage, gates, scores, and judge evidence.

Test the checkpoint, scoring, blinding, and holdout logic with `python3 -m unittest -v`.
