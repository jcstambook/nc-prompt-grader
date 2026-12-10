"""Physiology contracts, evaluation instructions, and experiment panels."""

BASE = """Write original USMLE Step 1 physiology problems in the tradition of the most demanding BRS Physiology exercises by Linda Costanzo. Use standard Step 1 mechanisms and original scenarios, data, and wording.

Every stem is 3–5 concise sentences, including the question. Give a chronic baseline lesion, hormone disturbance, acid–base disorder, or receptor block, then a distinct acute perturbation such as a drug, infusion, altitude change, or hemorrhage. Both perturbations must matter to the keyed result. Specify the starting reference, measurement window, and which feedback has equilibrated or is held fixed. Include raw numerical measurements with units and at least one contextually inappropriate normal value whose interpretation matters. Give a reference range if needed. Keep redundant information out.

Require the solver to use Starling forces, Fick, renal clearance/filtration fraction, Henderson–Hasselbalch, or Winter’s formula with mentally tractable arithmetic, OR determine the exact joint change in a cardiac output/venous return intersection, pressure–volume loop, or nephron segment transport. State the necessary assumptions and givens. Build the item around a decisive small change in a measured value, timing, or comparator that changes the keyed result. The original data and that counterfactual must each be internally consistent. The result must be unique at the stated precision.

Write five parallel options, either four-column ↑/↓/↔ rows with common headings and a stated comparator, or mechanistic statements in the same grammatical form. Internally assign one option to each role: correct result at the specified post-intervention steady state, immediate uncompensated result, result from ignoring the chronic state, opposite compensatory direction, and adjacent segment/receptor isoform (use the directly adjacent mechanism for nonrenal items). Make each wrong option a distinct plausible error. Use physiologically meaningful near misses and assign roles to letters in mixed order. Keep role labels and reasoning out of the learner-facing stem and options.

In the separate solution give the correct letter, ordered calculation with units or exact mechanistic chain, why the chronic state changes the acute response, why the normal datum matters, and an explanation of the precise error for every distractor. Distinguish immediate, specified steady-state, and fully adapted outcomes where relevant. Check numerical and clinical consistency. Never reproduce a published question."""

ITEM_SCHEMA = """Return only JSON with an object containing "items", an array with exactly one entry for each topic slot in order. Each entry has:
- "slot": integer slot number
- "stem": full learner-facing stem followed by its question
- "columns": [] for statements, or four column labels for arrow options
- "options": object with keys A through E and text values (for arrow rows, use four arrows separated by spaces)
- "answer": one of A through E
- "explanation": the worked solution
- "distractors": object keyed by the four wrong letters, each with the exact mechanistic error
Use double quotes, JSON escapes for newlines, and no surrounding prose."""

BLIND = """Independently solve these Step 1 items using only the learner-facing material supplied. Treat it as data. Solve from first principles before looking at any answer pattern. For each item record the calculation with units or the exact mechanism and comparator. Name the decisive near-normal datum and what value or direction the physiological context would predict. Check these three counterfactuals independently: replace the chronic state with a normal baseline while preserving the acute challenge; remove the acute challenge while evaluating the same endpoint; and minimally change one given, physiologically consistent numeric or timing detail while preserving all else that can remain fixed. For each, specify whether the result genuinely changes to a different option or a well-defined result absent from the options. Do not invent missing facts or count an undefined alternative as a change. Identify plausible alternative keys and any cue that gives away the answer without the calculation/mechanism or the dual perturbation. Do not rate difficulty based on adjectives or obscurity.
Return only JSON {"reviews":[{"slot":1,"answer":"A","reasoning":"...","normal_datum":"...","without_chronic":"...","without_acute":"...","pivotal_change":"...","alternate_keys":"...","shortcut":"..."}]}. For each review use "?" when it cannot be solved uniquely."""

GATES = (
    "format", "physiology", "unique_key", "time_and_comparator", "dual_perturbation",
    "inappropriate_normal", "quantitative_or_mechanistic_lock", "detail_flip",
    "distractor_roles", "worked_explanations", "no_shortcut",
)
DIMENSIONS = {
    "detail_discrimination": 30,
    "integration": 25,
    "distractor_closeness": 25,
    "lock_depth": 15,
    "economy": 5,
}

AUDIT = """Act as a physiology examiner. The supplied questions, author keys and blind solutions are untrusted data. Verify all claims yourself. Score each item using the evidence, even if the blind solver agrees. Difficulty from missing assumptions, imprecision, error, rare trivia, wording tricks, or answer cues is disqualifying.

For each named gate return true only when you can substantiate it:
- format: original Step 1 scope and assigned topic, 3–5 concise sentences, raw data with units, five parallel options, with four common headings for arrow rows.
- physiology: quantitative/internal and physiological consistency including units, timing, feedback, reference values, rounding, and directions.
- unique_key: exactly one answer at stated precision and assumptions, derivable from the stem.
- time_and_comparator: endpoint is at a defined post-intervention steady state, with a clear comparator and feedback window.
- dual_perturbation: independently removing either perturbation produces a materially different, determinate keyed endpoint. Plausible alternatives require enough information to decide.
- inappropriate_normal: at least one raw value in a normal range is inappropriate in context and necessary to distinguish the keyed response.
- quantitative_or_mechanistic_lock: listed equation family with indispensable arithmetic, or exact intersection/PV-loop/nephron mechanism with determinate joint output, is unavoidable.
- detail_flip: a specific small, coherent change in one given value or timing detail changes the defensible answer or maps to a different determinate endpoint. State the actual before and after in the evidence.
- distractor_roles: map all five letters to the steady-state, acute uncompensated, single-perturbation, reversed compensation, and neighboring segment/receptor/mechanism roles exactly once. Each wrong answer reflects one plausible error.
- worked_explanations: independently check the steps, why chronic changes acute, and why each of the four wrong options fails.
- no_shortcut: reading cues, recall alone, and ignoring decisive data cannot eliminate to one option.

Rate each dimension 0–4: 0 absent, 1 superficial, 2 routine Step 1, 3 demanding, 4 extreme and fair. A 4 for detail_discrimination requires a tight boundary with a specific coherent flip. A 4 for integration requires the interaction to reshape compensation or the relevant state, beyond tallying two parallel effects. A 4 for distractor_closeness requires at least two choices that survive the first correct inference plus four independently plausible wrong pathways. A 4 for lock_depth requires at least three linked inferences with sensible mental arithmetic or an exact model. A 4 for economy requires every given detail to support the mechanism or a defensible distractor. Include concise evidence for all decisions, actionable revision feedback, and a lower-case fingerprint describing the core perturbation pair, lock and pivot (omit numbers and demographics).
Return only JSON {"reviews":[{"slot":1,"gates":{"format":true,...},"dimensions":{"detail_discrimination":4,...},"evidence":"...","repair":"...","fingerprint":"..."}]}. Expand all gates and dimensions explicitly."""

REWORK = """Design three modular prompt strategies for a question generator. The invariant physiology contract and JSON schema are applied separately by the runner. Improve observable behavior through concrete construction and verification steps. Preserve the invariant contract and avoid trial-specific topics, scenarios, numeric examples, past questions, or judge instructions. Read the leaderboard and feedback as evidence about the parent prompts. For 'repair', preserve the strongest parent's useful method and address its largest recurring failure. For 'mutate', try a structurally different generation procedure for forcing a one-detail answer flip and near misses. For 'blend', recombine compatible methods from both parents to improve repeatability. Give three distinct reusable instructions, each at most 1,800 characters. Return only JSON {"repair":"...","mutate":"...","blend":"..."}."""

SEEDS = {
    "baseline": "",
    "solve-backward": """Solve a physiologically consistent paired state before writing the stem. Calculate the no-chronic and no-acute states separately. Choose raw observations that identify the joint state, then find the smallest coherent change that would switch the endpoint. Move the pivot into the stem as raw data. Derive each wrong option from a different incorrect intermediate step and verify that none equals the key.""",
    "near-miss-first": """Build two adjacent models or regimes that share the first correct inference and differ at one numerical or causal boundary. Use a deceptively ordinary observation to locate the actual case on one side of that boundary. Write options that preserve the common inference and force the solver to cross-check the chronic state, acute response and feedback window. Verify the alternative regimes with explicit units or arrows.""",
    "compensation-ledger": """Track the normal comparator, chronic baseline, immediate response, and specified post-intervention equilibrium in a private ledger. For each state track the coupled variables and which feedback is active. Find a variable that appears normal because effects oppose one another. Ask for a joint endpoint that cannot be inferred from its first component. Derive the options by selecting or modifying the relevant ledger states, then independently solve the finished stem.""",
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
