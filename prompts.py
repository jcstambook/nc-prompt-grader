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
One item per topic slot, in order. "columns" is [] for statement options; for a table, 2–6 headings, and each option is one row of cells split by " | ", e.g. "↑ | ↓ | ↔ | ↑↑" or "7.32 | ↓ | No change"."""

BLIND = """Answer these Step 1 questions using only each stem and its options. Work it out before looking for patterns in the options.
For each question give:
- "answer": the letter, or "?" if no single option is defensible
- "reasoning": 2-4 sentences, the steps you used
- "runner_up": the most tempting wrong letter and the detail that rules it out
- "giveaway": any cue (wording, length, a named diagnosis) that lets you answer without the reasoning, or "none"
Return only JSON {"reviews":[{"slot":1,"answer":"A","reasoning":"...","runner_up":"...","giveaway":"..."}]}."""

# 2026-12-12 (Carter): "intent of gauntlet is to provide questions that force 99th percentile understanding".
# A judge's opinion of difficulty can't show that, so difficulty is measured: the panel below answers each
# question blind. 99th percentile = the expert solver gets it right while a skimmer (strong model, first
# impression, no working ≈ a solid median student) and a novice both miss it, ideally on the same distractor.
SKIM = """You are a well-prepared second-year medical student with 20 seconds per question. Read each stem once and answer from first impression: the option your pattern recognition picks. Do no calculation and no step-by-step working.
Return only JSON {"reviews":[{"slot":1,"answer":"A","why":"one short sentence"}]}."""

CUE = """Each item below shows only the five answer options of a Step 1 question; the stem is hidden. Guess the keyed answer from the options alone (length, specificity, the odd one out, grammar, a pattern across options, an option that combines the others).
Return only JSON {"reviews":[{"slot":1,"answer":"A","cue":"the cue you used, or none"}]}."""

# Ablation: same blind solve, on stems whose deciding detail the auditor removed.
ABLATE_PROMPT = BLIND

PANEL_ROLES = {"solver": BLIND, "skimmer": SKIM, "novice": BLIND, "cue": CUE}

GATES = ("correct", "single_best", "fair")
# Each score is 0-3. Judged dimensions (auditor) + the measured one sum to 100.
# 2026-12-12 (Carter): "not difficult enough. should test in more niche situations" -> niche score.
DIMENSIONS = {"reasoning": 25, "lookalikes": 20, "data": 10, "clarity": 5, "niche": 10}
# "difficulty" = predicted % correct band once calibrate.py is accepted, else skimmer/novice discrimination.
MEASURED = {"difficulty": 30}
# A question can't pass unless both shortcut solvers miss it (discrimination >= 2).
MIN_DISCRIMINATION = 2
# A classic textbook vignette can't pass however well it is built (niche >= 2).
MIN_NICHE = 2
QUALITY_TARGET = 85  # 2026-12-12: a 2-step item can no longer pass on discrimination alone

AUDIT = """Grade these Step 1 practice questions. You get each question with the author's key and explanation, plus blind answers from an expert solver and from two shortcut solvers (a first-impression skimmer and a novice). Check the facts yourself; trust neither the author nor the solvers. If a shortcut solver's wrong answer is actually defensible from the stem, single_best is false.

Pass/fail checks (true only if you can confirm it):
- correct: the key is right, and the stem, options and explanation contain no factual errors.
- single_best: exactly one option is defensible from the stem.
- fair: the stem gives everything needed, and no cue in wording, length or grammar gives the answer away.

Scores, 0-3:
- reasoning: 0 recall of one fact; 1 one inference; 2 two linked steps; 3 three or more linked steps, including a calculation (Starling, Fick, clearance/FF, Henderson-Hasselbalch, Winter's) or a shift in a function curve, PV loop or nephron transport.
- lookalikes: 0 wrong options are easy to rule out; 1 one tempting wrong option; 2 two options differ by one deciding feature; 3 every wrong option is a specific trap: the acute uncompensated state, a single perturbation ignoring the baseline, an adjacent channel/receptor/segment, or an inverted compensation.
- data: 0 the stem names the answer or diagnosis; 1 it names the receptor, channel, hormone, drug or mechanism; 2 only raw numbers, nothing named; 3 that, plus a chronic baseline that changes the acute effect or an inappropriately normal value.
- clarity: 0 confusing; 1 wordy or ambiguous; 2 clear; 3 clear and every detail is needed.
- niche: 0 the classic vignette every review book uses for this topic; 1 a common variant; 2 an uncommon setting or combination of two conditions; 3 an edge case where the rule students memorize gives the wrong answer and only the underlying mechanism gets it right.

Also give "evidence" (1-3 sentences naming the deciding detail and any error), "repair" (one concrete change that would raise the lowest score), "fingerprint" (5-10 lowercase words naming the concept tested, no numbers) and "ablated_stem": the stem copied word for word except that the single deciding detail is removed or replaced with an uninformative normal value. Change nothing else.
Return only JSON {"reviews":[{"slot":1,"gates":{"correct":true,"single_best":true,"fair":true},"dimensions":{"reasoning":2,"lookalikes":3,"data":2,"clarity":3,"niche":2},"evidence":"...","repair":"...","fingerprint":"...","ablated_stem":"..."}]}."""

REWORK = """Suggest three improved methods for a question-writing prompt. The writer already gets the fixed rules and topics, so add only a method: how to build each question and how to check it.
- repair: keep what worked in the best parent and fix its assigned weakness.
- mutate: a different way of building the deciding detail and the look-alike options.
- blend: combine the strengths of both parents.
The goal is questions that separate the top 1% of students from the median: the median student's first impression must land on a specific trap, and only a full chain of reasoning reaches the key. item_feedback shows, per question, what the skimmer and novice answered; a question either of them got right was not hard enough, and an options-only guess that hit the key means the options leak it. shortcut_path means the expert still reached the key with the deciding detail removed, so the question was answerable without the intended reasoning: make the key depend on that detail. When predicted_pct_correct is present it is the share of real students predicted to get the question right (fit on real board questions): drive it down. Classic textbook scenarios are too easy: push each question into a niche situation where the memorized rule breaks.
Each method is at most 400 characters of plain steps; each verification is one check of at most 160 characters that says what to compare and how to tell it passed. No topic-specific content, sample questions or numbers. If "inspiration" is present, it holds prompts Carter pasted as the main source: build each method mainly from their techniques, rewritten as method steps, and keep their spirit over the parents' when the two conflict.
Return only JSON {"repair":{"target":"<assigned target>","method":"...","verification":"..."},"mutate":{...},"blend":{...}}."""

SEEDS = {
    "baseline": "",
    "solve-backward": "Before writing each stem, choose the answer and the two most tempting wrong answers. Then write the stem so that one given value or detail is what separates them.",
    "near-miss-first": "Start from two look-alike concepts in the topic (two receptors, segments or disorders). Write a stem where one deciding finding points to one and away from the other, and make both of them answer options.",
    "rule-breaker": "Name the rule students memorize for the topic, then find the uncommon situation where that rule gives the wrong answer. Set the stem there and make the rule's answer the most tempting distractor.",
}

# Leave the final panel untouched until selection is finished. All candidates
# evaluated together receive the same slots in the same order.
# Niche situations (2026-12-12): each topic is a standard concept plus the twist that breaks the usual
# rule, so a question can't be answered from the classic textbook vignette.
PANELS = (
    ("PAH clearance when plasma PAH exceeds its secretory transport maximum",
     "oxygen delivery by the Fick principle in carbon monoxide poisoning with a normal PaO2",
     "triple acid–base disorder: ketoacidosis with vomiting and a respiratory process (delta-delta)",
     "pressure–volume loop of chronic aortic regurgitation after an acute rise in afterload",
     "Starling forces and the edema safety factors (lymph flow, interstitial oncotic washout) in hypoalbuminemia",
     "potassium secretion with high aldosterone but low distal sodium and fluid delivery"),
    ("proximal bicarbonate reabsorption after a carbonic anhydrase inhibitor at high altitude",
     "Henderson–Hasselbalch in acute-on-chronic respiratory acidosis with renal compensation in place",
     "cardiac output–venous return intersection in a denervated transplanted heart during exercise",
     "renal plasma flow from PAH when renal vein PAH is not zero (extraction below 1)",
     "pressure–volume loop in diastolic dysfunction after loss of atrial contraction",
     "Fick principle with a left-to-right intracardiac shunt (oxygen step-up)"),
    ("angiotensin II efferent constriction in renal artery stenosis: GFR, filtration fraction, peritubular forces",
     "oxygen content and delivery in methemoglobinemia with a normal PaO2",
     "aldosterone escape: why primary hyperaldosteronism causes no edema",
     "mean systemic filling pressure after rapid transfusion in a venodilated patient",
     "expected PCO2 by Winter’s formula when lactic acidosis develops on top of chronic CO2 retention",
     "pressure–volume loop in dynamic outflow obstruction worsened by volume depletion"),
    ("pulmonary capillary Starling forces in high-altitude pulmonary edema with a normal left atrial pressure",
     "exercise Fick calculation in anemia versus polycythemia at the same cardiac output",
     "urine concentration with ADH after a loop diuretic has washed out the medullary gradient",
     "venous return when arteriolar dilation and venous pooling coexist in septic shock",
     "Henderson–Hasselbalch in salicylate toxicity with respiratory alkalosis plus metabolic acidosis",
     "glucose clearance and splay when the transport maximum falls (SGLT2 inhibition or pregnancy)"),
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
