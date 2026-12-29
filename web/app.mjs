import { html, parseRows, message, percent, difference, outcome, matchesFilter } from './ui.mjs';

const $ = selector => document.querySelector(selector);
const main = $('#main'), modal = $('#modal');
const demo = document.documentElement.hasAttribute('data-demo');
let config, datasets, runs, generation = 0, page = 0, displayed, timer;
const byId = (rows, key) => rows.find(row => row.id === key);
const name = id => byId(datasets, id)?.name ?? id;
const time = date => new Date(date).toLocaleString('en-GB', {
  month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', second: '2-digit'
});
const label = row => `${row.version} · ${time(row.created_at)} · ${row.id.slice(0, 6)}`;
const ms = n => n == null ? '—' : `${+n.toFixed(2)} ms`;
const cost = n => n == null ? '—' : '$' + n.toLocaleString('en', { maximumFractionDigits: 8 });
const badge = (text, tone = '') => html`<span class="badge ${tone}">${text}</span>`;
const verdict = ok => ok == null ? '—' : ok ? badge('Pass', 'green') : badge('Fail', 'red');
const code = data => html`<pre>${JSON.stringify(data, null, 2)}</pre>`;
const icon = path => html`<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor"
  stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="${path}"/></svg>`;
const plus = icon('M12 5v14M5 12h14');
const download = icon('M12 3v12m-5-5 5 5 5-5M4 16v4h16v-4');
const options = (rows, selected, title) => rows.map(row => html`<option value="${row.id}"
  ${row.id === selected ? 'selected' : ''}>${title(row)}</option>`);

function notify(msg) {
  clearTimeout(timer);
  const el = $('#notice');
  el.textContent = msg;
  el.hidden = false;
  timer = setTimeout(() => { el.hidden = true; }, 4800);
}

async function api(path, body, method = 'POST') {
  if (demo) throw Error('This action requires the local API.');
  const response = await fetch('./api/' + path, body === undefined ? {} : {
    method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body)
  });
  const result = await response.json();
  if (!response.ok) throw Error(message(result.detail));
  return result;
}

function save(data, filename) {
  const blob = new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' });
  const link = document.createElement('a');
  link.href = URL.createObjectURL(blob);
  link.download = filename;
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 5000);
}

async function load() {
  const n = ++generation;
  try {
    if (demo) {
      const fixture = await (await fetch('./demo.json')).json();
      datasets = fixture.datasets.map(d => ({ ...d, count: d.cases.length }));
      runs = fixture.runs;
    } else {
      const state = await Promise.all(['config', 'datasets', 'runs'].map(path => api(path)));
      if (n !== generation) return;
      [config, datasets, runs] = state;
    }
    $('#environment').innerHTML = demo
      ? html`<span class="status">Public demo</span><a href="https://github.com/BleSSSeDDD/agent-eval-platform">GitHub ↗</a>`
      : html`<span class="status">Local API</span><a href="./docs">API docs ↗</a>`;
    route();
  } catch (e) {
    failure(e);
  }
}

function failure(e) {
  main.innerHTML = html`<div class="empty panel"><p role="alert">${e.message}</p>
    <a class="btn" href="#runs">All runs</a> <button class="btn" id="reload">Retry</button></div>`;
  $('#reload').onclick = load;
}

const run = id => demo ? byId(runs, id) : api('runs/' + encodeURIComponent(id));
const dataset = id => demo ? byId(datasets, id) : api('datasets/' + encodeURIComponent(id));

async function route() {
  if (!runs) return;
  const n = ++generation;
  const [section, key] = location.hash.slice(1).split('/');
  const catalog = section === 'datasets';
  const pool = catalog ? datasets : runs;
  const id = byId(pool, key)?.id ?? pool[0]?.id;
  modal.close();
  document.title = (catalog ? 'Datasets' : 'Runs') + ' · Agent Eval';
  document.querySelectorAll('.nav a').forEach(el =>
    el.classList.toggle('active', el.hash === (catalog ? '#datasets' : '#runs')));
  main.setAttribute('aria-busy', 'true');
  try {
    const current = id && await (catalog ? dataset(id) : run(id));
    if (n !== generation) return;
    if (catalog) showDataset(current);
    else showRuns(current);
  } catch (e) {
    if (n === generation) failure(e);
  } finally {
    if (n === generation) main.removeAttribute('aria-busy');
  }
}

function showDataset(data) {
  main.innerHTML = html`<div class="title-row"><h1>Datasets</h1>
    ${demo ? '' : html`<button class="btn primary" id="import">${plus} Import dataset</button>`}</div>
    <section class="panel"><div class="row heading">
      <select aria-label="Dataset" id="dataset">${options(datasets, data.id, d => d.name + ' (' + d.count + ')')}</select>
      <div class="tools"><button id="save" class="btn">${download} Cases</button>
      ${demo ? '' : html`<button class="btn" id="new">New run</button>`}</div>
    </div>
    ${data.cases.map(item => html`<details class="case"><summary><span class="mono">${item.id}</span>
      ${badge(item.match)} ${item.calls ? badge(item.ordered ? 'Ordered' : 'Unordered') : ''}</summary>
      <div class="split"><div><h3>Input</h3>${code(item.input)}</div>
      <div><h3>Expected</h3>${code(item.expected)}</div></div>
      ${item.calls ? html`<h3>Expected tools</h3>${code(item.calls)}` : ''}</details>`)}
    </section>`;
  $('#dataset').onchange = e => { location.hash = 'datasets/' + e.target.value; };
  $('#save').onclick = () => save(data.cases, data.id + '.json');
  if (!demo) {
    $('#import').onclick = () => edit();
    $('#new').onclick = () => edit(data.id);
  }
}

function historyTable(current) {
  const size = 5, pages = Math.ceil(runs.length / size);
  const start = page * size;
  return html`<section class="panel history" aria-label="Run history"><div class="scroll">
    <table><thead><tr><th>Dataset</th><th>Version</th><th>Pass rate</th><th>Errors</th>
    <th>p95</th><th>Quality gate</th><th>Recorded</th></tr></thead><tbody>
    ${runs.slice(start, start + size).map(r => html`<tr data-run="${r.id}" class="${r.id === current.id ? 'selected' : ''}">
      <td><a href="#runs/${r.id}">${name(r.dataset_id)}</a></td><td class="mono">${r.version}</td>
      <td><div class="progress"><meter min="0" max="1" value="${r.pass_rate}"></meter>${percent(r.pass_rate)}</div></td>
      <td>${r.errors}</td><td>${ms(r.p95_latency_ms)}</td>
      <td>${verdict(r.gate_passed)}</td><td class="muted">${time(r.created_at)}</td>
    </tr>`)}</tbody></table></div>
    ${pages > 1 ? html`<div class="pagination"><button class="btn" id="prev" ${page ? '' : 'disabled'}>Previous</button>
      ${page + 1} / ${pages}<button class="btn" id="next" ${page + 1 < pages ? '' : 'disabled'}>Next</button></div>` : ''}
  </section>`;
}

function showRuns(report) {
  displayed = report;
  page = report ? Math.floor(runs.findIndex(r => r.id === report.id) / 5) : 0;
  main.innerHTML = html`<div class="title-row"><div class="tools"><h1>Evaluation runs</h1>${badge(runs.length)}</div>
    <div class="tools">${demo ? html`<button class="btn" id="export">${download} Export JSON</button>` :
      html`<button class="btn" id="refresh">Refresh</button><button class="btn primary" id="new">${plus} New run</button>`}</div></div>
    ${report ? html`<div id="history"></div><section id="report"></section>` :
      html`<div class="empty panel"><h2>Compare two search agents</h2>
      <p>Run a four-case dataset locally to see what happens when an agent ignores the city filter.</p>
      <button class="btn primary" id="start">Run v1 and v2</button> <a class="btn" href="#datasets">Browse datasets</a></div>`}`;
  if (!demo) {
    $('#new').onclick = () => edit(report?.dataset_id ?? 'demo');
    $('#refresh').onclick = load;
  }
  if (!report) {
    $('#start').onclick = async e => {
      const button = e.currentTarget;
      button.disabled = true;
      button.textContent = 'Running…';
      try {
        const first = await api('runs', { dataset_id: 'demo', version: 'v1' });
        const next = await api('runs', { dataset_id: 'demo', version: 'v2', baseline_id: first.id });
        history.replaceState(null, '', '#runs/' + next.id);
      } catch (e) {
        notify(e.message);
      }
      load();
    };
    return;
  }
  const historyView = () => {
    $('#history').innerHTML = historyTable(report);
    document.querySelectorAll('[data-run]').forEach(row =>
      row.onclick = e => { if (!e.target.closest('a')) location.hash = 'runs/' + row.dataset.run; });
    if ($('#next')) {
      $('#next').onclick = () => { page++; historyView(); };
      $('#prev').onclick = () => { page--; historyView(); };
    }
  };
  historyView();
  inspect(report, report.baseline_id);
}

let viewing = 0;
async function inspect(report, other, focus, filter = 'All') {
  const turn = ++viewing;
  const { results, calibration: c } = report;
  let previous, diff;
  if (other) {
    try {
      previous = await run(other);
      diff = demo ? difference(report, previous) : await api(`runs/${report.id}/compare/${other}`);
    } catch (e) {
      notify(e.message);
      previous = null;
      other = '';
    }
  }
  if (displayed !== report || turn !== viewing || !$('#report')) return;
  const choices = runs.filter(r => r.id !== report.id && r.dataset_id === report.dataset_id &&
    r.judge_model === report.judge_model);
  const fields = [['Cases passed', `${report.passed} / ${report.total}`], ['Threshold', percent(report.min_pass)],
    ['Model errors', results.filter(r => r.error).length], ['Mean time', ms(report.avg_latency_ms)]];
  if (report.judge_model) fields.push(['Judge errors', results.filter(r => r.judge_error).length]);
  if (diff) fields.push(['Improvements', diff.improvements.length], ['Regressions', diff.regressions.length]);
  if (report.input_tokens != null || report.output_tokens != null) {
    fields.push(['Tokens in / out', `${report.input_tokens ?? '—'} / ${report.output_tokens ?? '—'}`]);
  }
  if (report.cost_usd != null) fields.push(['Cost', cost(report.cost_usd)]);
  const filters = ['All', 'Failed', 'Unlabelled', 'Model error', ...(report.judge_model ? ['Judge error'] : []),
    ...(diff ? ['Improved', 'Regression'] : [])];
  $('#report').innerHTML = html`<div class="title-row">
    <div class="tools"><h2>${name(report.dataset_id)}</h2>${badge(report.version)}<small class="mono muted">${report.id.slice(0, 8)}</small></div>
    <div class="tools">${choices.length ? html`<label class="tools">Compare with
      <select id="baseline"><option value="">None</option>${options(choices, other, label)}</select></label>` : ''}
      ${demo ? '' : html`<button class="btn" id="export">${download} Export JSON</button>`}</div></div>
    <div class="panel">
      <dl class="stats">${fields.map(([title, value]) => html`<div><dt>${title}</dt><dd>${value}</dd></div>`)}</dl>
      ${report.judge_model ? html`<details class="case"><summary>Judge calibration · ${report.judge_model}</summary>
        <dl class="stats">${Object.entries(c).map(([k, v]) => html`<div><dt>${k.toUpperCase()}</dt>
        <dd>${k.length === 2 ? v : percent(v)}</dd></div>`)}</dl></details>` : ''}
      ${demo && report.dataset_id === 'internhub'
        ? html`<p class="note">Recorded Ollama responses on five synthetic pages. Only the six evaluated fields are shown. Each page must match every field. Timings include model loading.</p>` : ''}
      ${(report.baseline_id ?? '') !== (other ?? '') ? html`<p class="note">Changing this view leaves the original gate and exported report intact.</p>` : ''}
      <div class="workspace">
        <aside><div class="case-toolbar"><strong>Cases</strong>
          <select aria-label="Filter cases" id="filter">${filters.map(f => html`<option ${f === filter ? 'selected' : ''}>${f}</option>`)}</select>
        </div><div id="case-list"></div></aside>
        <div id="details"></div>
      </div>
    </div>`;
  $('#export').onclick = () => save(report, 'run-' + report.id + '.json');
  if ($('#baseline')) $('#baseline').onchange = e => inspect(report, e.target.value, focus);
  function selectCase(id) {
    const rows = results.filter(r => matchesFilter(r, filter, diff));
    const chosen = rows.find(r => r.case.id === id) || rows.find(r => !r.passed) ||
      rows.find(r => outcome(r, diff) === 'Improved') || rows[0];
    focus = chosen?.case.id;
    $('#case-list').innerHTML = html`${rows.map(r => html`<button data-case="${r.case.id}" aria-pressed="${r === chosen}">
      <span class="mono">${r.case.id}</span>${badge(outcome(r, diff), r.passed && !r.judge_error ? 'green' : 'red')}</button>`)}`;
    document.querySelectorAll('[data-case]').forEach(button => button.onclick = () => selectCase(button.dataset.case));
    $('#details').innerHTML = chosen
      ? detail(chosen, previous?.results.find(r => r.case.id === focus))
      : html`<p class="muted">No matching cases.</p>`;
    document.querySelectorAll('[data-label]').forEach(button => button.onclick = async () => {
      const human_ok = JSON.parse(button.dataset.label);
      const group = button.closest('fieldset');
      group.disabled = true;
      try {
        if (demo) {
          chosen.human_ok = human_ok;
          notify('Label stored in this tab. Export to keep it after reload.');
        } else {
          const updated = await api(`runs/${report.id}/labels/${chosen.case.id}`, { human_ok }, 'PUT');
          Object.assign(report, updated);
        }
        if (turn === viewing) await inspect(report, other, focus, filter);
      } catch (e) {
        notify(e.message);
      } finally {
        group.disabled = false;
      }
    });
  }
  $('#filter').onchange = e => { filter = e.target.value; selectCase(focus); };
  selectCase(focus);
}

function detail(row, before) {
  const { case: item, prediction: p } = row;
  const errors = r => html`
    ${r.error ? html`<p class="error">Model error · ${r.error}</p>` : ''}
    ${r.judge_error ? html`<p class="error">Judge error · ${r.judge_error}</p>` : ''}`;
  const trace = (title, calls) => html`<div><h3>${title}</h3>
    ${calls == null ? 'Not checked' : calls.length ? calls.map((call, i) => html`<div class="step">
      <span class="mono">${i + 1}. ${call.name}</span>${code(call.arguments)}</div>`) : 'No calls'}</div>`;
  const timings = [p.latency_ms == null ? '' : ms(p.latency_ms), p.cost_usd == null ? '' : cost(p.cost_usd),
    p.input_tokens == null ? '' : p.input_tokens + ' in', p.output_tokens == null ? '' : p.output_tokens + ' out'];
  return html`<div class="row"><h2 class="mono">${item.id}</h2><span class="muted">${timings.filter(Boolean).join(' · ')}</span></div>
    <div class="tools checks">${badge(item.match)}
    ${[['Output', row.output_ok], ['Tools', row.calls_ok], ['Judge', row.judge_ok]].map(([label, ok]) =>
      ok == null ? '' : html`<span>${label} ${verdict(ok)}</span>`)}</div>
    ${errors(row)}
    ${row.reason ? html`<p>Judge · ${row.reason}</p>` : ''}
    <h3>Input</h3>${code(item.input)}
    <div class="split">
      <div><h3>Expected</h3>${code(item.expected)}</div>
      <div><h3>Output</h3>${row.error ? 'Unavailable' : code(p.output)}</div>
      ${before ? html`<div><h3>Baseline · ${verdict(before.passed)}</h3>
        ${errors(before)}${before.error ? '' : code(before.prediction.output)}</div>` : ''}
    </div>
    ${item.calls || p.calls.length || before?.prediction.calls.length
      ? html`<details open><summary>Tool calls · ${item.calls ? item.ordered ? 'Ordered' : 'Unordered' : 'Trace only'}</summary>
        <div class="split">${trace('Expected', item.calls)}${trace('Actual', p.calls)}
        ${before ? trace('Baseline', before.prediction.calls) : ''}</div></details>` : ''}
    ${row.error ? '' : html`<fieldset class="tools"><legend>Human review${demo ? ' · temporary' : ''}</legend>
      ${[['Correct', true], ['Incorrect', false], ['Clear', null]].map(([text, value]) =>
      html`<button class="btn" data-label="${JSON.stringify(value)}" aria-pressed="${value != null && value === row.human_ok}">${text}</button>`)}
    </fieldset>`}`;
}

function edit(datasetId) {
  const isRun = !!datasetId;
  modal.innerHTML = html`<form>
    <div class="row"><h2 id="modal-title">${isRun ? 'New run' : 'Import dataset'}</h2>
      <button type="button" class="btn" aria-label="Close" id="cancel">✕</button></div>
    ${isRun ? html`<label>Dataset<select name="dataset">${options(datasets, datasetId, d => d.name)}</select></label>
      <div class="split"><label>Version<input name="version" maxlength="100" required></label>
      <label>Minimum pass rate (%)<input type="number" name="threshold" min="0" max="100" step="any" value="100" required></label></div>
      ${config.judge_model ? html`<label><input type="checkbox" name="judge"> Judge with ${config.judge_model}</label>` : ''}
      <label>Baseline<select name="baseline"></select></label>
      ${config.langfuse ? html`<p>Langfuse tracing is enabled for this run.</p>` : ''}` :
      html`<label>Dataset name<input name="title" maxlength="100" required></label>`}
    <label>${isRun ? 'Predictions' : 'Cases'} · JSON array<input type="file" accept=".json,application/json" id="file"></label>
    <textarea name="rows" spellcheck="false" aria-label="JSON"></textarea>
    <small id="hint" class="muted"></small>
    <div class="error" role="alert"></div>
    <button class="btn primary" type="submit">${isRun ? 'Run evaluation' : 'Import'}</button>
  </form>`;
  const form = $('form'), field = form.elements, error = $('form .error');
  $('#cancel').onclick = () => modal.close();
  field.rows.placeholder = isRun ? '[{"id":"case-1","output":"ok"}]' :
    '[{"id":"case-1","input":"ping","expected":"ok"}]';
  if (isRun) {
    const baselines = () => {
      const model = field.judge?.checked ? config.judge_model : null;
      const eligible = runs.filter(r => r.dataset_id === field.dataset.value && r.judge_model === model);
      field.baseline.innerHTML = html`<option value="">None</option>${options(eligible, null, label)}`;
    };
    const sync = () => {
      const builtin = field.dataset.value === 'demo';
      field.version.value = builtin ? 'v2' : '';
      field.rows.required = !builtin;
      $('#hint').textContent = builtin ? 'Leave predictions blank to run the local v1 or v2 agent.' :
        'Provide one prediction per case. Use the same case IDs.';
      baselines();
    };
    field.dataset.onchange = sync;
    if (field.judge) field.judge.onchange = baselines;
    sync();
  } else field.rows.required = true;
  const submit = $('form [type="submit"]');
  $('#file').onchange = async e => {
    const file = e.target.files[0];
    if (!file) return;
    submit.disabled = true;
    try {
      field.rows.value = await file.text();
    } catch (e) {
      error.textContent = e.message;
    } finally { submit.disabled = false; }
  };
  form.onsubmit = async e => {
    e.preventDefault();
    error.textContent = '';
    submit.disabled = true;
    const caption = submit.textContent;
    submit.textContent = 'Working…';
    try {
      const rows = field.rows.value.trim();
      const saved = isRun ? await api('runs', {
        dataset_id: field.dataset.value, version: field.version.value, min_pass: +field.threshold.value / 100,
        baseline_id: field.baseline.value || null, judge: !!field.judge?.checked,
        predictions: rows ? parseRows(rows) : undefined
      }) : await api('datasets', { name: field.title.value, cases: parseRows(rows) });
      if (!form.isConnected || !modal.open) return;
      modal.close();
      history.replaceState(null, '', (isRun ? '#runs/' : '#datasets/') + saved.id);
      load();
    } catch (e) {
      error.textContent = e.message;
    } finally {
      submit.disabled = false;
      submit.textContent = caption;
    }
  };
  modal.showModal();
}

window.addEventListener('hashchange', route);
load();
