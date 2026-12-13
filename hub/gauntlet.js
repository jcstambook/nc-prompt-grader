const endpoint = '/api/prompt-gauntlet';
const $ = id => document.getElementById(id);
let state;
let busy = false;
let lastToken;
let intakeToken;
const guidance = {
  generator: 'Paste this into NeuralConsult → Questions → Customization Notes (Basic, one question per listed topic). Finish the set, then use NC Keys → Export question set → Download JSON and paste that file here.',
  solver: 'Use a fresh model conversation for the blind solve. Give it only this prompt.',
  auditor: 'Send this prompt to a fresh model conversation to grade the questions.',
  ablation: 'Use a fresh model conversation: the same blind solve, on stems with the deciding detail removed.',
  rewriter: 'Send this prompt to a fresh model conversation to create the next round of prompt strategies.',
};

function el(tag, text, parent) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  parent?.append(node);
  return node;
}

function notice(text, error = false) {
  $('message').textContent = text;
  $('message').classList.toggle('error', error);
}

function button(text, callback, parent) {
  const node = el('button', text, parent);
  node.type = 'button';
  node.className = 'quiet';
  node.addEventListener('click', callback);
  return node;
}

async function copy(text) {
  try {
    await navigator.clipboard.writeText(text);
    notice('Copied to clipboard.');
  } catch {
    notice('Clipboard unavailable. Open the prompt and copy its text.', true);
  }
}

function download(filename, data) {
  const href = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2) + '\n'], { type: 'application/json' }));
  const link = document.createElement('a');
  link.href = href;
  link.download = filename;
  link.click();
  setTimeout(() => URL.revokeObjectURL(href), 1000);
}

const savedSlots = job => job.totalSlots > job.remainingSlots?.length
  ? ` · ${job.totalSlots - job.remainingSlots.length}/${job.totalSlots} saved`
  : '';

function board(rows, parent) {
  const wrap = el('div', undefined, parent);
  wrap.className = 'table-scroll';
  const table = el('table', undefined, wrap);
  const head = el('tr', undefined, el('thead', undefined, table));
  for (const label of ['Prompt', 'At quality target', 'Lower quartile', 'Mean', 'Valid', 'Most common misses']) {
    const cell = el('th', label, head);
    cell.scope = 'col';
  }
  const body = el('tbody', undefined, table);
  for (const row of rows) {
    const tr = el('tr', undefined, body);
    const failures = { ...row.failures };
    if (row.construction) {
      delete failures.invalid_or_missing_item;
      for (const [problem, count] of Object.entries(row.construction)) {
        const label = problem === 'invalid_or_missing_item' ? problem : problem + ' format';
        failures[label] = count;
      }
    }
    const notes = Object.entries(failures).sort((a, b) => b[1] - a[1]).slice(0, 3)
      .map(([key, count]) => key.replaceAll('_', ' ') + ' (' + count + ')').join(', ');
    const prompt = el('td', row.name, tr);
    if (row.experiment) {
      const method = el('details', undefined, prompt);
      const author = row.experiment.source === 'rewriter' ? 'Modeler' : 'Built-in strategy';
      el('summary', author + ' · ' + row.experiment.target.replaceAll('_', ' '), method);
      el('p', row.experiment.verification, method);
    }
    for (const value of [row.qualified + '/' + row.slots, row.lowerQuartile, row.mean.toFixed(1), row.valid, notes || '—']) el('td', value, tr);
  }
}

function cells(text) {
  const t = text.trim();
  if (t.includes('|')) return t.replace(/^\||\|$/g, '').split('|').map(cell => cell.trim());
  return /^[↑↓↔]{1,2}(?:\s+[↑↓↔]{1,2})+$/.test(t) ? t.split(/\s+/) : [t];
}

function question(item, parent) {
  const pane = el('details', undefined, parent);
  el('summary', 'Question ' + item.slot, pane);
  el('p', item.stem, pane);
  const letters = Object.keys(item.options);
  if (item.columns.length) {
    // Arrow-table question: one row per option, cells split like the engine does.
    const table = el('table', undefined, el('div', undefined, pane));
    table.parentElement.className = 'table-scroll';
    const head = el('tr', undefined, el('thead', undefined, table));
    for (const label of ['', ...item.columns]) el('th', label, head);
    const body = el('tbody', undefined, table);
    for (const key of letters) {
      const row = el('tr', undefined, body);
      for (const cell of [key, ...cells(item.options[key])]) el('td', cell, row);
    }
  } else {
    const options = el('ol', undefined, pane);
    options.type = 'A';
    for (const key of letters) el('li', item.options[key], options);
  }
  const key = el('details', undefined, pane);
  el('summary', 'Show solution', key);
  el('p', 'Correct answer ' + item.answer, key);
  el('p', item.explanation, key);
  for (const [letter, explanation] of Object.entries(item.distractors)) el('p', letter + ' · ' + explanation, key);
}

const modeLabel = mode => mode === 'automatic' ? 'Automatic models' : 'NeuralConsult';
const conversion = `Transcribe this exported question-set PDF as JSON. I’ll supply the exact prompt I used separately. Return a single JSON object with keys source ("NeuralConsult"), label, prompt (copy my exact prompt verbatim), and items. Each item needs slot (starting at 1), stem, columns ([] unless the options form a table: then the table's headings, and each option is that row's cells joined with " | "), and options (object with the original A–E letter labels and text). Also include answer (original keyed letter, or null), explanation (verbatim, or null), and distractors (object keyed by wrong answer letters, with only explanations actually present in the export). Copy numbers, units, arrows, and wording exactly. Never infer a missing answer or rationale. If a necessary graph or figure cannot be faithfully transcribed, flag that item separately for manual review.`;

function showIntake() {
  const queued = state.intake;
  $('intake-state').textContent = queued ? queued.label + ' · ' + queued.job.role + savedSlots(queued.job) : 'Ready';
  $('intake-job').hidden = !queued;
  if (intakeToken !== queued?.job.token) {
    intakeToken = queued?.job.token;
    $('intake-answer').value = '';
  }
  const results = $('intake-results');
  results.replaceChildren();
  for (const set of state.imported || []) {
    const report = el('details', undefined, el('article', undefined, results));
    report.open = set === state.imported[0];
    el('summary', `${set.label} · ${set.qualified}/${set.slots} at quality target`, report);
    const tried = set.findings.filter(item => typeof item.correct === 'boolean');
    const yours = tried.length ? ` · you got ${tried.filter(item => item.correct).length}/${tried.length}` : '';
    el('p', `${set.source} · ${set.valid} valid · mean quality score ${set.mean.toFixed(1)}${yours}`, report);
    button('Download set and original prompt', () => {
      const { source, label, prompt, items } = set;
      download('question-set-' + set.id + '.json', { source, label, prompt, items });
    }, report);
    const original = el('details', undefined, report);
    el('summary', 'Original generation prompt', original);
    el('pre', set.prompt, original);
    for (const item of set.findings) {
      const detail = el('details', undefined, report);
      const mark = item.correct === true ? ' · you ✓' : item.correct === false ? ' · you ✗ (' + (item.chosen || '?') + ')' : '';
      el('summary', 'Question ' + item.slot + ' · quality ' + item.grade + mark, detail);
      if (item.errors.length) el('p', item.errors.map(error => error.replaceAll('_', ' ')).join(', '), detail);
      if (item.evidence) el('p', item.evidence, detail);
      if (item.repair) el('p', item.repair, detail);
    }
  }
}

function showResults() {
  $('champion').replaceChildren();
  for (const [mode, champ] of Object.entries(state.champions || { neuralconsult: state.champion })) {
    const row = el('div', undefined, $('champion'));
    row.className = 'row';
    const bar = state.bars?.[mode];
    el('p', modeLabel(mode) + ' champion · ' + champ.name + (bar ? ' · bar ' + bar : ''), row).className = 'job-title';
    button('Copy ' + modeLabel(mode) + ' champion prompt', () => copy(champ.prompt), row);
  }
  const history = $('history');
  history.replaceChildren();
  if (!state.history.length) el('p', 'Completed runs will appear here.', history).className = 'muted';
  for (const run of state.history) {
    const pane = el('details', undefined, el('article', undefined, history));
    pane.open = run === state.history[0];
    el('summary', 'Run ' + run.number + ' · ' + modeLabel(run.mode) + ' · ' + new Date(run.finished).toLocaleDateString(), pane);
    el('p', (run.promoted ? 'Promoted ' : 'Retained ') + run.selected + ' as champion. Holdout leader · ' + run.leader, pane);
    if (run.decision) el('p', run.decision, pane).className = 'muted';
    if (run.bar) el('p', run.bar.after > run.bar.before ? `Bar raised ${run.bar.before} → ${run.bar.after}` : `Bar held at ${run.bar.after}`, pane).className = 'muted';
    if (run.items.length) el('p', 'Practice set · ' + run.practiceSource, pane);
    el('h3', 'Holdout results', pane);
    board(run.rounds.at(-1), pane);
    const stages = el('details', undefined, pane);
    el('summary', 'Development rounds', stages);
    run.rounds.slice(0, -1).forEach((rows, index) => {
      el('h3', 'Round ' + (index + 1), stages);
      board(rows, stages);
    });
    if (!run.items.length) {
      el('p', 'No questions cleared the quality threshold for this set.', pane).className = 'muted';
      continue;
    }
    const actions = el('div', undefined, pane);
    actions.className = 'actions';
    button('Download practice JSON', () => download('practice-' + run.number + '.json', {
      items: run.items.map(({ id, slot, stem, columns, options }) => ({ id, slot, stem, columns, options })),
    }), actions);
    button('Download solutions JSON', () => download('solutions-' + run.number + '.json', {
      solutions: run.items.map(({ id, slot, answer, explanation, distractors }) => ({ id, slot, answer, explanation, distractors })),
    }), actions);
    for (const item of run.items) question(item, pane);
  }
}

function showInspiration() {
  const saved = state.inspiration || [];
  $('inspiration-state').textContent = saved.length + ' saved';
  const list = $('inspiration-list');
  list.replaceChildren();
  for (const entry of saved) {
    const pane = el('details', undefined, list);
    el('summary', entry.label + ' · ' + new Date(entry.added).toLocaleDateString(), pane);
    el('pre', entry.text, pane).className = 'prompt-text';
    button('Remove', () => update({ action: 'uninspire', id: entry.id }, 'Prompt removed.'), pane);
  }
}

function render(next) {
  state = next;
  const job = state.pending;
  $('run-state').textContent = job ? `Run ${state.active.number} · ${job.stage}` : 'Ready';
  $('start-panel').hidden = Boolean(job);
  $('job-panel').hidden = !job;
  if (lastToken !== job?.token) {
    $('answer').value = '';
    lastToken = job?.token;
  }
  if (job) {
    $('job-title').textContent = 'Step ' + (job.completedJobs + 1) + ' · ' + job.role +
      (job.candidate ? ' · ' + job.candidate : '') + savedSlots(job);
    const needsSet = job.role === 'generator' && job.mode !== 'automatic';
    $('job-help').textContent = needsSet ? guidance.generator : 'Automatic processing resumes at the next scheduled check.';
    $('manual-summary').textContent = needsSet ? 'NeuralConsult prompt and response' : 'Manual override';
    $('manual-help').textContent = needsSet ? '' : guidance[job.role];
    if ($('manual-job').dataset.token !== job.token) {
      $('manual-job').open = needsSet;
      $('manual-job').dataset.token = job.token;
    }
    $('job-preview').value = job.text;
  }
  showInspiration();
  showIntake();
  showResults();
}

async function update(command, success) {
  if (busy) return;
  busy = true;
  for (const node of document.querySelectorAll('button')) node.disabled = true;
  notice(command ? 'Saving…' : 'Checking for updates…');
  try {
    const response = await fetch(endpoint, command ? {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(command),
    } : undefined);
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || 'Unable to load the gauntlet.');
    render(data);
    notice(success || '');
  } catch (error) {
    notice(error.message, true);
    if (!state) $('run-state').textContent = 'Unavailable';
  } finally {
    busy = false;
    for (const node of document.querySelectorAll('button')) node.disabled = false;
  }
}

$('refresh').addEventListener('click', () => update());
$('copy-job').addEventListener('click', () => copy(state.pending.text));
$('start').addEventListener('submit', event => {
  event.preventDefault();
  update({ action: 'start', mode: $('mode').value, count: Number($('count').value) }, 'Run started.');
});
$('response').addEventListener('submit', event => {
  event.preventDefault();
  update({ action: 'submit', token: state.pending.token, response: $('answer').value }, 'Response saved.');
});
$('cancel').addEventListener('click', () => {
  if (window.confirm('Cancel this tournament and discard its unfinished results?')) {
    update({ action: 'cancel', token: state.pending.token }, 'Run canceled.');
  }
});
$('inspire').addEventListener('submit', async event => {
  event.preventDefault();
  await update({ action: 'inspire', label: $('inspiration-label').value, text: $('inspiration-text').value }, 'Prompt saved. The next modeler step uses it.');
  if (!$('message').classList.contains('error')) $('inspiration-label').value = $('inspiration-text').value = '';
});
$('copy-conversion').addEventListener('click', () => copy(conversion));
$('copy-intake').addEventListener('click', () => copy(state.intake.job.text));
$('intake').addEventListener('submit', async event => {
  event.preventDefault();
  try {
    const raw = $('set-data').value.trim() || await $('set-file').files[0]?.text() || '';
    const data = JSON.parse(raw.replace(/^```(?:json)?\s*([\s\S]*?)\s*```$/i, '$1'));
    if (data && !Array.isArray(data) && typeof data === 'object') {
      await update({ ...data, action: 'import' }, 'Set queued for automatic grading.');
      return;
    }
  } catch { /* Report a single format error for paste and file intake. */ }
  notice('Provide a valid JSON question set with its original prompt.', true);
});
$('intake-response').addEventListener('submit', event => {
  event.preventDefault();
  update({ action: 'submit', token: state.intake.job.token, response: $('intake-answer').value }, 'Response saved.');
});
update();
