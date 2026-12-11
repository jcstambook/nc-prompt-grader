"""Generator contract, grading prompts and topic panels. Source of truth for the hosted
copy too: `python3 prompts.py --js > ../ownsite/_worker.js/gauntlet/prompts.js`."""

# Carter's own directive (2026-12-11), verbatim: the fixed base every contender's method is added to.
# Pasted into NeuralConsult Customization Notes as is.
BASE = """DIRECTIVE: Generate USMLE Step 1 physiology questions modeled on Linda Costanzo’s hardest BRS problems.
- Black-Box Stems (3–5 sentences, zero hand-holding): Never name the receptor, channel, hormone, or mechanism in the stem. Present a patient or experiment with BOTH a baseline chronic state AND an acute unnamed intervention (e.g., "Agent X," infusion, altitude, hemorrhage), giving ONLY raw input/output numbers (ABGs, clearances, pressures, osmolarities) including one "inappropriately normal" value.
- Quantitative/Mechanistic Lock: Every question MUST require either (a) mental math via Starling, Fick, clearance/FF, Henderson-Hasselbalch, or Winter’s formula, OR (b) deducing the shift in cardiac/vascular function curves, PV loops, or downstream nephron transport.
- Enticing Distractors (A–E): Zero word-overlap with the stem. Use 4-column ↑/↓/↔ arrow tables or tight mechanistic statements built strictly as: [Correct steady-state cascade], [Acute uncompensated state], [Single-perturbation result ignoring baseline], [Adjacent channel/receptor/nephron segment], and [Inverted compensatory response].
- Explain: Show step-by-step math or curve shifts, how the baseline state alters the acute effect, and why each tempting distractor fails."""

ITEM_SCHEMA = """Return only JSON: {"items":[{"slot":1,"stem":"...","columns":[],"options":{"A":"...","B":"...","C":"...","D":"...","E":"..."},"answer":"C","explanation":"...","distractors":{"A":"why A is wrong","B":"...","D":"...","E":"..."}}]}
One item per topic slot, in order. "columns" is [] for statement options, or four headings when every option is four arrows like "↑ ↓ ↔ ↑"."""

BLIND = """Answer these Step 1 questions using only each stem and its options. Work it out before looking for patterns in the options.
For each question give:
- "answer": the letter, or "?" if no single option is defensible
- "reasoning": 2-4 sentences, the steps you used
- "runner_up": the most tempting wrong letter and the detail that rules it out
- "giveaway": any cue (wording, length, a named diagnosis) that lets you answer without the reasoning, or "none"
Return only JSON {"reviews":[{"slot":1,"answer":"A","reasoning":"...","runner_up":"...","giveaway":"..."}]}."""

GATES = ("correct", "single_best", "fair")
# Weights sum to 100; each score is 0-3.
DIMENSIONS = {"reasoning": 35, "lookalikes": 30, "data": 25, "clarity": 10}
QUALITY_TARGET = 80

AUDIT = """Grade these Step 1 practice questions. You get each question with the author's key and explanation, plus a blind solver's answer. Check the facts yourself; trust neither the author nor the solver.

Pass/fail checks (true only if you can confirm it):
- correct: the key is right, and the stem, options and explanation contain no factual errors.
- single_best: exactly one option is defensible from the stem.
- fair: the stem gives everything needed, and no cue in wording, length or grammar gives the answer away.

Scores, 0-3:
- reasoning: 0 recall of one fact; 1 one inference; 2 two linked steps; 3 three or more linked steps, including a calculation (Starling, Fick, clearance/FF, Henderson-Hasselbalch, Winter's) or a shift in a function curve, PV loop or nephron transport.
- lookalikes: 0 wrong options are easy to rule out; 1 one tempting wrong option; 2 two options differ by one deciding feature; 3 every wrong option is a specific trap: the acute uncompensated state, a single perturbation ignoring the baseline, an adjacent channel/receptor/segment, or an inverted compensation.
- data: 0 the stem names the answer or diagnosis; 1 it names the receptor, channel, hormone, drug or mechanism; 2 only raw numbers, nothing named; 3 that, plus a chronic baseline that changes the acute effect or an inappropriately normal value.
- clarity: 0 confusing; 1 wordy or ambiguous; 2 clear; 3 clear and every detail is needed.

Also give "evidence" (1-3 sentences naming the deciding detail and any error), "repair" (one concrete change that would raise the lowest score) and "fingerprint" (5-10 lowercase words naming the concept tested, no numbers).
Return only JSON {"reviews":[{"slot":1,"gates":{"correct":true,"single_best":true,"fair":true},"dimensions":{"reasoning":2,"lookalikes":3,"data":2,"clarity":3},"evidence":"...","repair":"...","fingerprint":"..."}]}."""

REWORK = """Suggest three improved methods for a question-writing prompt. The writer already gets the fixed rules and topics, so add only a method: how to build each question and how to check it.
- repair: keep what worked in the best parent and fix its assigned weakness.
- mutate: a different way of building the deciding detail and the look-alike options.
- blend: combine the strengths of both parents.
Each method is at most 400 characters of plain steps; each verification is one check of at most 160 characters that says what to compare and how to tell it passed. No topic-specific content, sample questions or numbers.
Return only JSON {"repair":{"target":"<assigned target>","method":"...","verification":"..."},"mutate":{...},"blend":{...}}."""

SEEDS = {
    "baseline": "",
    "solve-backward": "Before writing each stem, choose the answer and the two most tempting wrong answers. Then write the stem so that one given value or detail is what separates them.",
    "near-miss-first": "Start from two look-alike concepts in the topic (two receptors, segments or disorders). Write a stem where one deciding finding points to one and away from the other, and make both of them answer options.",
    "compensation": "Set the question after the body has started compensating, so that one value looks normal or moves the unexpected way. Ask for the state after compensation.",
}

# Leave the final panel untouched until selection is finished. All candidates
# evaluated together receive the same slots in the same order.
PANELS = (
    ("renal clearance and filtration fraction", "Fick cardiac output or oxygen delivery",
     "Winter’s formula and mixed acid–base physiology", "left ventricular pressure–volume loop",
     "systemic capillary fluid exchange using Starling forces", "distal nephron transport"),
    ("proximal tubule and loop transport", "Henderson–Hasselbalch and respiratory compensation",
     "cardiac output and venous return intersection", "renal plasma flow and extraction",
     "pressure–volume loop and ventricular compliance", "Fick principle during altered oxygen demand"),
    ("efferent arteriolar tone and peritubular Starling forces", "Fick principle with altered oxygen content",
     "renal tubular transport and segment-specific hormone action", "venous return and right atrial pressure",
     "Winter’s formula with a preexisting respiratory disturbance", "pressure–volume loop and loading conditions"),
    ("pulmonary capillary Starling forces", "exercise Fick calculation with altered hemoglobin",
     "urinary concentration and medullary gradient", "venous return with altered vascular capacitance",
     "Henderson–Hasselbalch with changed ventilation", "clearance and filtration fraction under vasoactive challenge"),
)


def topic_list(topics):
    """Topics as a numbered list, so the generator text pastes cleanly into NC."""
    return f"Write {len(topics)} questions, one per topic, in this order:\n" + "\n".join(
        f"{slot}. {topic}" for slot, topic in enumerate(topics, 1))


if __name__ == "__main__":
    import json
    import sys
    if sys.argv[1:] == ["--js"]:
        names = ("BASE", "ITEM_SCHEMA", "BLIND", "AUDIT", "REWORK", "SEEDS", "GATES",
                 "DIMENSIONS", "QUALITY_TARGET", "PANELS")
        data = {name: globals()[name] for name in names}
        print("// Generated from nc-prompt-grader/prompts.py (python3 prompts.py --js). Edit there.")
        print("export const prompts = " + json.dumps(data, indent=2, ensure_ascii=False) + ";")
