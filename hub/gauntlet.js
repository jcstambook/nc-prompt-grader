const endpoint = '/api/prompt-gauntlet';
const $ = id => document.getElementById(id);
let state;
let busy = false;
let lastToken;
const guidance = {
  generator: 'Paste this prompt into a fresh NeuralConsult generation session, then copy the full response including the keyed explanations.',
  solver: 'Use a fresh model conversation for the blind solve. Give it only this prompt.',
  auditor: 'Send this prompt to a fresh model conversation for the physiology and difficulty audit.',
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
    const notes = Object.entries(row.failures).sort((a, b) => b[1] - a[1]).slice(0, 3)
      .map(([key, count]) => key.replaceAll('_', ' ') + ' (' + count + ')').join(', ');
    for (const value of [row.name, row.qualified + '/' + row.slots, row.lowerQuartile, row.mean.toFixed(1), row.valid, notes || '—']) el('td', value, tr);
  }
}

function question(item, parent) {
  const pane = el('details', undefined, parent);
  el('summary', 'Question ' + item.slot, pane);
  el('p', item.stem, pane);
  if (item.columns.length) el('p', item.columns.join(' | '), pane);
  const options = el('ol', undefined, pane);
  options.type = 'A';
  for (const key of ['A', 'B', 'C', 'D', 'E']) el('li', item.options[key], options);
  const measured = item.student;
  let student = 'Student difficulty pending first-attempt results.';
  if (measured) {
    student = measured.missRate.toFixed(1) + '% missed · ' + measured.attempts + ' first attempts · ' + measured.cohort;
    student += measured.percentile === null ? ' · Insufficient data for a percentile.'
      : ` · ${measured.percentile.toFixed(2)} percentile${measured.meetsTarget ? ' · Meets 99th-percentile goal' : ''}`;
  }
  el('p', student, pane).className = 'muted';
  const key = el('details', undefined, pane);
  el('summary', 'Show solution', key);
  el('p', 'Correct answer ' + item.answer, key);
  el('p', item.explanation, key);
  for (const [letter, explanation] of Object.entries(item.distractors)) el('p', letter + ' · ' + explanation, key);
}

function showResults() {
  $('champion').replaceChildren();
  const label = el('p', 'Current champion · ' + state.champion.name, $('champion'));
  label.className = 'job-title';
  button('Copy champion prompt', () => copy(state.champion.prompt), $('champion'));
  const history = $('history');
  history.replaceChildren();
  if (!state.history.length) el('p', 'Completed runs will appear here.', history).className = 'muted';
  for (const run of state.history) {
    const pane = el('details', undefined, el('article', undefined, history));
    pane.open = run === state.history[0];
    el('summary', 'Run ' + run.number + ' · ' + new Date(run.finished).toLocaleDateString(), pane);
    el('p', (run.promoted ? 'Promoted ' : 'Retained ') + run.selected + ' as champion. Holdout leader · ' + run.leader, pane);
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
    $('job-title').textContent = 'Step ' + (job.completedJobs + 1) + ' · ' + job.role + (job.candidate ? ' · ' + job.candidate : '');
    $('job-help').textContent = guidance[job.role];
    $('job-preview').value = job.text;
  }
  $('student-status').textContent = state.performance.cohort
    ? 'Active cohort · ' + state.performance.cohort + ' · ' + state.performance.referenceCount + ' reference questions'
    : 'No student results imported yet.';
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
  update({ action: 'start', count: Number($('count').value) }, 'Run started.');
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
$('performance').addEventListener('submit', event => {
  event.preventDefault();
  try {
    const data = JSON.parse($('performance-data').value);
    update({ ...data, action: 'performance' }, 'Student results saved.');
  } catch {
    notice('Paste a complete student-results JSON object.', true);
  }
});
update();
