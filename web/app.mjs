import {canEdit, connect, downloadReport, fetchApi} from './access.mjs';
import {classRate, groupedRate} from './statistics.mjs';
import {
  html, message, percent, rateFromPercent, encodeRows, readResponse, gateReason, evidence,
  difference, outcome, matchesFilter
} from './ui.mjs';

const $ = selector => document.querySelector(selector);
const main = $('#main'), modal = $('#modal');
const demo = document.documentElement.hasAttribute('data-demo');
let demoDifferences;
let evaluators = [], config, datasets, runs, generation = 0, page = 0, displayed, timer;
let writes = Promise.resolve();
const pageSize = 50;
const byId = (rows, key) => rows.find(row => row.id === key);
const name = id => {
  const item = byId(datasets, id);
  if (!item) return id;
  return datasets.some(d => d.id !== id && d.name === item.name)
    ? item.name + ' · ' + id.slice(0, 8) : item.name;
};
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
  const response = await fetchApi(path, body === undefined ? {} : {
    method, headers: { 'Content-Type': 'application/json' },
    body: typeof body === 'string' ? body : JSON.stringify(body)
  });
  const text = await response.text();
  if (!response.ok && !text.startsWith('{')) throw Error('Request failed (' + response.status + ').');
  const result = readResponse(text);
  if (!response.ok) throw Object.assign(Error(message(result.detail)), {status:response.status});
  return result;
}

function downloadFile(url, filename) {
  const link = document.createElement('a');
  link.href = url;
  link.download = filename;
  link.click();
}

function save(data, filename) {
  const blob = new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' });
  const url = URL.createObjectURL(blob);
  downloadFile(url, filename);
  setTimeout(() => URL.revokeObjectURL(url), 5000);
}

async function load() {
  const n = ++generation;
  try {
    if (demo) {
      const fixture = readResponse(await (await fetch('./demo.json')).text());
      demoDifferences = fixture.differences;
      datasets = fixture.datasets.map(d => ({ ...d, count: d.cases.length }));
      runs = fixture.runs;
    } else {
      const state = await Promise.all(['config', 'datasets', 'runs', 'evaluators'].map(path => api(path)));
      if (n !== generation) return;
      [config, datasets, runs, evaluators] = state;
    }
    if (demo) $('#environment').innerHTML =
      html`<span class="status">Public demo</span><a href="https://github.com/BleSSSeDDD/agent-eval-platform">GitHub ↗</a>`;
    await route();
  } catch (e) {
    if (n === generation) failure(e);
  }
}

function failure(e) {
  main.innerHTML = html`<div class="empty panel"><p role="alert">${e.message}</p>
    <a class="btn" href="#runs">All runs</a> <button class="btn" id="reload">Retry</button></div>`;
  $('#reload').onclick = load;
}

const dataset = id => demo ? byId(datasets, id) : api('datasets/' + encodeURIComponent(id));

async function route() {
  if (!runs) return;
  if (!JSON.rawJSON) notify('This browser may round numbers on screen. Server exports preserve original values.');
  const n = ++generation;
  const [path, query] = location.hash.slice(1).split('?');
  const [section, key, extra] = path.split('/');
  const catalog = section === 'datasets';
  const pool = catalog ? datasets : runs;
  const id = key || pool[0]?.id;
  clearTimeout(displayed?.searchTimer);
  displayed = null;
  modal.close();
  document.title = (catalog ? 'Datasets' : 'Runs') + ' · Agent Eval';
  document.querySelectorAll('.nav a').forEach(el =>
    el.classList.toggle('active', el.hash === (catalog ? '#datasets' : '#runs')));
  main.setAttribute('aria-busy', 'true');
  main.inert = true;
  try {
    if ((section && !['runs','datasets'].includes(section)) || extra !== undefined ||
        (key && !/^[a-zA-Z0-9][a-zA-Z0-9._-]{0,95}$/.test(key))) {
      throw Error('Invalid link.');
    }
    await writes;
    if (n !== generation) return;
    if (key && !byId(pool, key) && !demo) {
      const state = await Promise.all(['datasets', 'runs'].map(path => api(path)));
      if (n !== generation) return;
      [datasets, runs] = state;
    }
    const current = byId(catalog ? datasets : runs, id);
    if (key && !current) throw Error((catalog ? 'Dataset' : 'Run') + ' not found · ' + key);
    const params = new URLSearchParams(query);
    const view = current && !catalog ? {
      id, baseline: params.get('baseline') ?? current.baseline_id, turn:0,
      filter: params.get('filter') || 'All', q: params.get('q') || '', pending: new Set()
    } : null;
    const data = catalog ? await dataset(id) : view && await openRun(view, params.get('case'));
    if (n !== generation) return;
    if (catalog) showDataset(data);
    else showRuns(view, data, params.get('case'));
  } catch (e) {
    if (n === generation) failure(e);
  } finally {
    if (n === generation) {
      main.removeAttribute('aria-busy');
      main.inert = false;
    }
  }
}

function showDataset(data) {
  main.innerHTML = html`<div class="title-row"><h1>Datasets</h1>
    ${demo ? '' : html`<button class="btn primary" id="import">${plus} Import dataset</button>`}</div>
    <section class="panel"><div class="row heading">
      <select aria-label="Dataset" id="dataset">${options(datasets, data.id, d => name(d.id) + ' (' + d.count + ')')}</select>
      <div class="tools"><button id="save" class="btn">${download} Cases</button>
      <button id="template" class="btn">${download} Predictions template</button>
      ${demo ? '' : html`<button class="btn" id="new">New run</button>`}</div>
    </div>
    ${data.cases.map(item => html`<details class="case"><summary><span class="mono">${item.id}</span>
      ${badge(item.match)} ${item.calls ? badge(item.ordered ? 'Ordered' : 'Unordered') : ''}</summary>
      <div class="split"><div><h3>Input</h3>${code(item.input)}</div>
      <div><h3>Expected</h3>${code(item.expected)}</div></div>
      ${item.calls ? html`<h3>Expected tools</h3>${code(item.calls)}` : ''}</details>`)}
    </section>`;
  $('#dataset').onchange = e => { location.hash = 'datasets/' + e.target.value; };
  $('#save').onclick = () => demo ? save(data.cases, data.id + '.json')
    : downloadReport('datasets/' + data.id + '/export', data.id + '.json').catch(e => notify(e.message));
  $('#template').onclick = () => save(data.cases.map(item => ({id:item.id,output:null})),
    data.id + '.predictions.json');
  if (!demo) {
    $('#import').onclick = () => edit();
    $('#new').onclick = () => edit(data.id);
    if (!canEdit(config.role)) {
      $('#new').remove();
      $('#import').remove();
    }
  }
}

async function openRun(view, focus) {
  try {
    return await fetchPage(view, 0, focus);
  } catch (error) {
    // Older CLI runs could reference a baseline that was never saved in this database.
    if (error.status !== 404 || view.baseline != null) throw error;
    view.baseline = '';
    if (['Improved','Regression'].includes(view.filter)) view.filter = 'All';
    const data = await fetchPage(view, 0, focus);
    if (!data.report.baseline_id) throw error;
    notify('The original baseline is unavailable. Showing this run alone.');
    return data;
  }
}

// A static demo has the whole report in memory. Keep the unfiltered run and
// its JSON export in sync when a temporary label is edited.
function demoProgress(report) {
  const rows = [];
  let labelled = 0;
  for (const {case:item, human_ok, judge_ok} of report.results) {
    if (human_ok == null) continue;
    labelled++;
    if (judge_ok == null) continue;
    const group = JSON.stringify(item.input, (_, value) =>
      value && Object.getPrototypeOf(value) === Object.prototype
        ? Object.fromEntries(Object.keys(value).sort().map(key => [key, value[key]])) : value);
    const status = human_ok ? (judge_ok ? 'tp' : 'fn') : (judge_ok ? 'fp' : 'tn');
    rows.push({group, status});
  }
  const tpr = classRate(rows, 'tp', 'fn'), tnr = classRate(rows, 'tn', 'fp');
  const tp = tpr.correct, tn = tnr.correct, fp = tnr.n - tn, fn = tpr.n - tp;
  Object.assign(report.calibration, {tp, tn, fp, fn, tpr:tpr.rate, tnr:tnr.rate,
    recall:tpr.rate, precision:tp + fp ? tp / (tp + fp) : null,
    f1:2*tp + fp + fn ? 2*tp / (2*tp + fp + fn) : null});
  return {labelled, rates:{tpr, tnr}};
}

async function fetchPage(view, offset, focus) {
  const {id, filter, q, baseline} = view;
  if (!demo) {
    const params = new URLSearchParams({offset, limit:pageSize, filter, q, compact:true});
    if (baseline != null) params.set('baseline_id', baseline);
    if (focus) params.set('focus', focus);
    return api('runs/' + id + '/page?' + params);
  }
  const report = byId(runs, id);
  const base = byId(runs, baseline);
  if (baseline && !base) throw Error('Baseline not found.');
  const comparison = base ? difference(report, base) : null;
  const results = report.results.filter(r => matchesFilter(r, filter, comparison) &&
    r.case.id.toLowerCase().includes(q.toLowerCase()));
  return {report:{...report, results}, comparison, differences:demoDifferences?.[id], previous:base?.results ?? [], matched:results.length,
    ...demoProgress(report), offset:0, limit:pageSize};
}

function remember(view) {
  const query = new URLSearchParams();
  if (view.focus) query.set('case', view.focus);
  if (view.filter !== 'All') query.set('filter', view.filter);
  if (view.q) query.set('q', view.q);
  if (view.baseline !== (view.frame.report.baseline_id ?? '')) query.set('baseline', view.baseline);
  history.replaceState(null, '', '#runs/' + view.id + (query.size ? '?' + query : ''));
}

function historyTable(current, choices) {
  const size = 5, pages = Math.ceil(choices.length / size);
  const start = page * size;
  if (!choices.length) return html`<div class="panel note">No runs match this search.</div>`;
  return html`<section class="panel history" aria-label="Run history"><div class="scroll">
    <table><thead><tr><th>Dataset</th><th>Version</th><th>Pass rate</th><th>Errors</th>
    <th>p95</th><th>Quality gate</th><th>Recorded</th></tr></thead><tbody>
    ${choices.slice(start, start + size).map(r => html`<tr data-run="${r.id}" class="${r.id === current.id ? 'selected' : ''}">
      <td><a href="#runs/${r.id}">${name(r.dataset_id)}</a></td><td class="mono">${r.version}</td>
      <td><div class="progress"><meter min="0" max="1" value="${r.pass_rate}"></meter>${percent(r.pass_rate)}</div></td>
      <td>${r.errors}</td><td>${ms(r.p95_latency_ms)}</td>
      <td>${verdict(r.gate_passed)}</td><td class="muted">${time(r.created_at)}</td>
    </tr>`)}</tbody></table></div>
    ${pages > 1 ? html`<div class="pagination"><button class="btn" id="prev" ${page ? '' : 'disabled'}>Previous</button>
      ${page + 1} / ${pages}<button class="btn" id="next" ${page + 1 < pages ? '' : 'disabled'}>Next</button></div>` : ''}
  </section>`;
}

function showRuns(view, frame, focus) {
  const report = frame?.report;
  displayed = view;
  page = report ? Math.floor(runs.findIndex(r => r.id === report.id) / 5) : 0;
  main.innerHTML = html`<div class="title-row"><div class="tools"><h1>Evaluation runs</h1>${badge(runs.length)}
      ${report ? html`<input type="search" id="run-query" aria-label="Find run" placeholder="Find run or dataset">` : ''}</div>
    <div class="tools">${demo ? html`<button class="btn" id="export">${download} Export JSON</button>` :
      html`<button class="btn" id="refresh">Refresh</button><button class="btn primary" id="new">${plus} New run</button>`}</div></div>
    ${report ? html`<div id="history"></div><section id="report"></section>` :
      html`<div class="empty panel"><h2>Compare two search agents</h2>
      <p>Run a four-case dataset locally to see what happens when an agent ignores the city filter.</p>
      <button class="btn primary" id="start">Run v1 and v2</button> <a class="btn" href="#datasets">Browse datasets</a></div>`}`;
  if (!demo) {
    $('#new').onclick = () => edit(report?.dataset_id ?? 'demo');
    $('#refresh').onclick = load;
    if (!canEdit(config.role)) $('#new').remove();
  }
  if (!report) {
    if (!canEdit(config?.role)) {
      $('#start').parentElement.innerHTML = html`<h2>No runs yet</h2>
        <p>An editor can start a run in this project.</p><a class="btn" href="#datasets">Browse datasets</a>`;
      return;
    }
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
  const search = $('#run-query');
  const historyView = () => {
    const term = search.value.trim().toLowerCase();
    const choices = runs.filter(r => [r.id, r.version, name(r.dataset_id)].some(s => s.toLowerCase().includes(term)));
    $('#history').innerHTML = historyTable(report, choices);
    document.querySelectorAll('[data-run]').forEach(row =>
      row.onclick = e => { if (!e.target.closest('a')) location.hash = 'runs/' + row.dataset.run; });
    if ($('#next')) {
      $('#next').onclick = () => { page++; historyView(); };
      $('#prev').onclick = () => { page--; historyView(); };
    }
  };
  search.oninput = () => { page = 0; historyView(); };
  historyView();
  inspect(view, frame, focus);
}

function calibration(frame) {
  const {report:{calibration:c, id:runId}, labelled, calibration_groups:groups} = frame;
  const paired = c.tp + c.fp + c.fn + c.tn;
  const review = html`<a href="./studio.html#review?run=${runId}">Review answers</a>`;
  if (!paired) return html`<p>No paired decisions. ${labelled ? 'No evaluator verdict for the labelled answers.' :
    'Add shared labels to compare the evaluator with human decisions.'} ${review}</p>`;
  const {tpr,tnr} = frame.rates ??= {tpr:groupedRate(groups.tpr), tnr:groupedRate(groups.tnr)};
  function row(name, {correct, n, rate, interval, method, groups}, filter) {
    const misses = n - correct;
    return html`<tr><th scope="row">${name}</th>
      <td>${n ? correct + ' / ' + n : 'No labels'}
        ${n > groups ? html`<small>· ${groups} ${groups === 1 ? 'input' : 'inputs'}</small>` : ''}</td>
      <td>${percent(rate)}</td>
      <td>${interval ? html`${interval.map(percent).join(' – ')} <small>${method}</small>` : '—'}</td>
      <td>${misses ? html`<button type="button" class="btn" data-mismatch="${filter}">${filter} (${misses})</button>` : n ? '0' : '—'}</td>
    </tr>`;
  }
  return html`<div class="scroll"><table aria-label="Human and evaluator decisions">
    <thead><tr><th>Human label</th><th>Matched</th><th>Rate</th><th>95% interval</th><th>Disagreements</th></tr></thead>
    <tbody>${row('Correct · TPR', tpr, 'False fail')}${row('Incorrect · TNR', tnr, 'False pass')}</tbody>
  </table></div>
  <p>${paired} paired · ${labelled-paired} without a verdict · Precision ${percent(c.precision)} · Recall ${percent(c.recall)} · F1 ${percent(c.f1)}</p>
  ${[tpr,tnr].some(r => r.n > r.groups) ? html`<p class="muted">We resample repeated inputs as groups and omit intervals for a single group or identical bounds.</p>` : ''}
  <p class="muted">Shared answer labels only. These labels may have been reviewed after seeing the results. ${review}</p>`;
}

function inspect(view, frame, focus) {
  const {report, comparison:diff, previous} = frame;
  view.frame = frame;
  view.baseline ??= report.baseline_id ?? '';
  const choices = runs.filter(r => r.id !== report.id && r.dataset_id === report.dataset_id &&
    r.judge_model === report.judge_model && (r.evaluator_id ?? null) === (report.evaluator_id ?? null));
  const errors = report.model_errors ?? report.results.filter(r => r.error).length;
  const fields = [['Cases passed', `${report.passed} / ${report.total}`], ['Threshold', percent(report.min_pass)],
    ['Model errors', errors], ['Mean time', ms(report.avg_latency_ms)]];
  if (report.evaluator_id) fields.push(['Evaluator', report.evaluator_name + ' · v' + report.evaluator_version]);
  if (report.judge_model || report.evaluator_id) fields.push(['Judge errors', report.judge_errors ?? report.results.filter(r => r.judge_error).length]);
  if (report.scored != null && report.scored !== report.total) fields.push(['Scored', report.scored + ' / ' + report.total]);
  if (diff) {
    const excluded = diff.counts?.excluded ?? diff.excluded?.length;
    fields.push(['Improvements', diff.counts?.improvements ?? diff.improvements.length],
      ['Regressions', diff.counts?.regressions ?? diff.regressions.length]);
    if (excluded) fields.push(['Excluded', excluded]);
  }
  if (report.input_tokens != null || report.output_tokens != null) {
    fields.push(['Tokens in / out', `${report.input_tokens ?? '—'} / ${report.output_tokens ?? '—'}`]);
  }
  if (report.cost_usd != null) fields.push(['Cost', cost(report.cost_usd)]);
  const filters = ['All', 'Failed', 'Unlabelled', 'Model error', ...(report.judge_model || report.evaluator_id ? ['Judge error','False pass','False fail'] : []),
    ...(diff ? ['Improved', 'Regression'] : [])];
  $('#report').innerHTML = html`<div class="title-row">
    <div class="tools"><h2>${name(report.dataset_id)}</h2>${badge(report.version)}<small class="mono muted">${report.id.slice(0, 8)}</small></div>
    <div class="tools">${choices.length ? html`<label class="tools">Compare with
      <select id="baseline"><option value="">None</option>${options(choices, view.baseline, label)}</select></label>` : ''}
      <a class="btn" href="./studio.html#analytics?baseline_id=${report.id}">Analytics</a>
      ${demo ? '' : html`<a class="btn" href="./studio.html#ci?run=${report.id}&baseline=${view.baseline || ''}">Quality gates</a>
      <button class="btn" id="export">${download} Export JSON</button>`}</div></div>
    <div class="panel">
      <dl class="stats">${fields.map(([title, value]) => html`<div><dt>${title}</dt><dd>${value}</dd></div>`)}</dl>
      ${!report.gate_passed ? html`<p class="note">Recorded gate · ${badge(gateReason(report), 'red')}</p>` : ''}
      ${report.judge_model || report.evaluator_id ? html`<details class="case" ${view.showCalibration ? 'open' : ''}>
        <summary>Human agreement · ${report.evaluator_name || report.judge_model}</summary>
        <div id="calibration"></div></details>` : ''}
      ${['failed','pending'].includes(report.export_status) ? html`<div class="note tools" id="trace-status">
        Langfuse · ${report.export_error || 'Delivery unconfirmed. Verify receipt before retrying.'}<button id="retry" class="btn">Retry export</button></div>` : ''}
      ${demo && report.dataset_id === 'internhub'
        ? html`<p class="note">Recorded Ollama responses on five synthetic pages. Only the six evaluated fields are shown. Each page must match every field. Timings include model loading.</p>` : ''}
      ${(report.baseline_id ?? '') !== view.baseline ? html`<div class="note tools">
        Changing this view leaves the original gate and exported report intact.
        ${diff ? html`<button class="btn" id="comparison">Export comparison</button>` : ''}
      </div>` : ''}
      <div class="workspace">
        <aside><div class="case-toolbar"><strong>Cases</strong>
          <select aria-label="Filter cases" id="filter">${filters.map(f => html`<option ${f === view.filter ? 'selected' : ''}>${f}</option>`)}</select>
        </div><div class="case-search"><input type="search" id="case-query" aria-label="Find case" placeholder="Find case by ID" value="${view.q}" maxlength="100">
          <small id="progress" role="status"></small></div>
          <div id="case-list"></div><div class="pagination" id="case-pages"></div></aside>
        <div id="details"></div>
      </div>
    </div>`;
  $('#export').onclick = () => demo ? save(byId(runs, report.id), 'run-' + report.id + '.json')
    : downloadReport('runs/' + report.id + '/export', 'run-' + report.id + '.json').catch(e => notify(e.message));
  if (!canEdit(config?.role)) $('#retry')?.remove();
  if ($('#comparison')) $('#comparison').onclick = async e => {
    const button = e.currentTarget, baseline_id = view.baseline;
    button.disabled = true;
    try {
      const all = demo ? diff : await api(`runs/${report.id}/compare/${baseline_id}`);
      save({run_id:report.id, baseline_id, dataset_id:report.dataset_id, ...all},
        'comparison-' + report.id + '.json');
    } catch (e) { notify(e.message); }
    finally { button.disabled = false; }
  };
  if ($('#retry')) $('#retry').onclick = async e => {
    const button = e.currentTarget;
    button.disabled = true;
    try {
      const result = await api(`runs/${report.id}/export-traces`, {});
      if (result.export_status === 'sent') button.parentElement.textContent = 'Exported to Langfuse';
      else notify(result.export_error || 'Export failed.');
    } catch (e) { notify(e.message); }
    finally { button.disabled = false; }
  };

  const list = $('#case-list'), query = $('#case-query'), workspace = $('.workspace');
  async function change(patch, offset = 0, selected) {
    clearTimeout(view.searchTimer);
    const turn = ++view.turn;
    workspace.setAttribute('aria-busy', 'true');
    $('#details').inert = true;
    list.inert = true;
    const next = {...view, ...patch};
    if (!next.baseline && ['Improved','Regression'].includes(next.filter)) next.filter = 'All';
    try {
      await writes;
      const data = await fetchPage(next, typeof offset === 'function' ? offset() : offset, selected);
      if (turn !== view.turn || displayed !== view) return;
      const typing = document.activeElement === query, cursor = query.selectionStart;
      Object.assign(view, {filter:next.filter, q:next.q, baseline:next.baseline});
      inspect(view, data, selected);
      if (typing) {
        $('#case-query').focus({preventScroll:true});
        $('#case-query').setSelectionRange(cursor, cursor);
      }
    } catch (e) {
      if (turn !== view.turn || displayed !== view) return;
      notify(e.message);
      $('#filter').value = view.filter;
      if ($('#baseline')) $('#baseline').value = view.baseline;
      query.value = view.q;
      workspace.removeAttribute('aria-busy');
      $('#details').inert = false;
      list.inert = false;
    }
  }

  if ($('#baseline')) $('#baseline').onchange = e => change({baseline:e.target.value}, frame.offset, view.focus);
  $('#filter').onchange = e => change({filter:e.target.value});
  if ($('#calibration')) {
    const element = $('#calibration');
    element.parentElement.ontoggle = () => {
      if (!element.isConnected) return;
      view.showCalibration = element.parentElement.open;
      if (view.showCalibration) progress();
    };
    element.onclick = event => {
      const filter = event.target.closest('[data-mismatch]')?.dataset.mismatch;
      if (filter) change({filter, q:''});
    };
  }
  query.oninput = () => {
    view.turn++;
    clearTimeout(view.searchTimer);
    view.searchTimer = setTimeout(() => change({q:query.value.trim()}), 200);
  };
  function progress() {
    $('#export').disabled = !!view.pending.size;
    $('#progress').textContent = frame.labelled + ' / ' + (report.total - errors) + ' reviewed' +
      (view.pending.size ? ' · Saving…' : '');
    const element = $('#calibration');
    if (element?.parentElement.open) element.innerHTML = calibration(frame);
  }

  function selectCase(id) {
    const rows = report.results;
    const chosen = rows.find(r => r.case.id === id) || rows.find(r => !r.passed) ||
      rows.find(r => outcome(r, diff) === 'Improved') || rows[0];
    view.focus = chosen?.case.id;
    remember(view);
    for (const button of list.children) button.setAttribute('aria-pressed', button.dataset.case === view.focus);
    const active = list.querySelector('[aria-pressed=true]');
    if (active) {
      const top = active.offsetTop;
      if (top < list.scrollTop) list.scrollTop = top;
      else if (top + active.offsetHeight > list.scrollTop + list.clientHeight) {
        list.scrollTop = top + active.offsetHeight - list.clientHeight;
      }
    }
    $('#details').innerHTML = chosen
      ? detail(chosen, previous.find(r => r.case.id === view.focus), report.id, frame.differences?.[view.focus])
      : html`<p class="muted">No matching cases.</p>`;
    if (!chosen || chosen.error) return;
    const group = $('#details fieldset');
    group.disabled = view.pending.has(view.focus) || !canEdit(config?.role);
    group.onclick = e => {
      const button = e.target.closest('[data-label]');
      if (!button || group.disabled || workspace.hasAttribute('aria-busy')) return;
      const key = chosen.case.id, human_ok = JSON.parse(button.dataset.label);
      view.pending.add(key);
      group.disabled = true;
      progress();
      // Keep server progress in write order even if the reviewer switches cases.
      writes = writes.then(async () => {
        if (demo) {
          chosen.human_ok = human_ok;
          Object.assign(frame, demoProgress(byId(runs, report.id)));
          notify('Label stored in this tab. Export to keep it after reload.');
        } else {
          const updated = await api(`runs/${report.id}/labels/${key}`, {human_ok}, 'PATCH');
          chosen.human_ok = updated.human_ok;
          frame.labelled = updated.labelled;
          report.calibration = updated.calibration;
          frame.calibration_groups = updated.calibration_groups;
          frame.rates = null;
        }
      }).catch(e => notify(e.message)).finally(() => {
        view.pending.delete(key);
        if (displayed !== view || frame !== view.frame) return;
        progress();
        const refocus = view.focus === key && document.activeElement === document.body;
        if (['Unlabelled','False pass','False fail'].includes(view.filter) &&
            !matchesFilter(chosen, view.filter, diff)) {
          const index = rows.indexOf(chosen);
          rows.splice(index, 1);
          frame.matched--;
          const next = view.focus === key ? (rows[index] ?? rows.at(-1))?.case.id : view.focus;
          if (!rows.length && frame.matched) change({}, frame.offset);
          else renderList(next);
        } else if (view.focus === key) {
          $('#details fieldset').disabled = false;
          for (const item of document.querySelectorAll('#details [data-label]')) {
            item.setAttribute('aria-pressed', chosen.human_ok != null && chosen.human_ok === JSON.parse(item.dataset.label));
          }
        }
        if (refocus) $('#details [data-label="' + button.dataset.label + '"]')?.focus({preventScroll:true});
      });
    };
  }
  function renderList(id) {
    list.innerHTML = html`${report.results.map(r => html`<button data-case="${r.case.id}">
      <span class="mono">${r.case.id}</span>${badge(outcome(r, diff), r.passed && !r.judge_error ? 'green' : 'red')}</button>`)}`;
    const end = frame.offset + report.results.length;
    const pager = $('#case-pages');
    pager.hidden = !frame.offset && end >= frame.matched;
    if (!pager.hidden) {
      pager.innerHTML = html`<button id="back" class="btn" aria-label="Previous cases" ${frame.offset ? '' : 'disabled'}>←</button>
        <small>${frame.offset + 1}–${end} of ${frame.matched}</small>
        <button id="more" class="btn" aria-label="Next cases" ${end === frame.matched ? 'disabled' : ''}>→</button>`;
      $('#back').onclick = () => change({}, Math.max(0, frame.offset - frame.limit));
      // Saving a label may remove the current case from the Unlabelled page.
      $('#more').onclick = () => change({}, () => frame.offset + report.results.length);
    }
    selectCase(id);
  }
  list.onclick = e => {
    const button = e.target.closest('[data-case]');
    if (button) selectCase(button.dataset.case);
  };
  progress();
  renderList(focus);
}

function vacancyDiff(row, changes) {
  const fields = {company_name:'Company',position_name:'Position',min_salary:'Minimum salary',
    location:'Location',application_deadline:'Application deadline',tech_stack:'Tech stack'};
  const value = v => v == null || v === '' ? 'Not provided' :
    Array.isArray(v) ? v.join(', ') : typeof v === 'string' ? v : JSON.stringify(v);
  const title = vacancy => vacancy.company_name + ' · ' + vacancy.position_name;
  const rows = changes.flatMap(change => {
    if (change.kind === 'invalid') return [html`<tr><th>Invalid format</th>
      <td>Vacancy list</td><td>${change.path.join(' / ')} ${change.reason}</td></tr>`];
    const ref = row.case.expected[change.expected], actual = row.prediction.output[change.actual];
    if (!ref) return [html`<tr><th>Extra vacancy</th><td>—</td><td>${title(actual)}</td></tr>`];
    if (!actual) return [html`<tr><th>Missing vacancy</th><td>${title(ref)}</td><td>—</td></tr>`];
    return change.fields.map(field => html`<tr>
      <th scope="row">${fields[field]}${row.case.expected.length > 1 ? html`<small>${title(ref)}</small>` : ''}</th>
      <td>${value(ref[field])}</td><td>${value(actual[field])}</td>
    </tr>`);
  });
  return html`<div class="scroll"><table class="differences" aria-label="Vacancy differences">
    <thead><tr><th>Difference</th><th>Expected</th><th>Agent output</th></tr></thead>
    <tbody>${rows}</tbody></table></div>`;
}

function detail(row, before, runId, differences) {
  const { case: item, prediction: p } = row;
  const errors = r => html`
    ${r.error ? html`<p class="error">Model error · ${r.error}</p>` : ''}
    ${r.judge_error ? html`<p class="error">Judge error · ${r.judge_error}</p>` : ''}`;
  const trace = (title, calls) => html`<div><h3>${title}</h3>
    ${calls == null ? 'Not checked' : calls.length ? calls.map((call, i) => html`<div class="step">
      <span class="mono">${i + 1}. ${call.name}</span>${code(call.arguments)}</div>`) : 'No calls'}</div>`;
  const timings = [p.latency_ms == null ? '' : ms(p.latency_ms), p.cost_usd == null ? '' : cost(p.cost_usd),
    p.input_tokens == null ? '' : p.input_tokens + ' in', p.output_tokens == null ? '' : p.output_tokens + ' out'];
  return html`<div class="row"><h2 class="mono">${item.id}</h2>
      <div class="tools"><span class="muted">${timings.filter(Boolean).join(' · ')}</span>
      <a href="./studio.html#traces?run=${runId}&case=${item.id}">Trace ↗</a></div></div>
    <div class="tools checks">
    ${[[row.evaluator_id ? 'Dataset check (reference)' : 'Output', row.output_ok], ['Tools', row.calls_ok],
      [row.evaluator_id ? 'Evaluator' : item.match === 'judge' ? 'Judge' : 'Judge (advisory)', row.judge_ok]].map(([label, ok]) =>
      ok == null ? '' : html`<span>${label} ${verdict(ok)}</span>`)}</div>
    ${row.metric_score != null ? html`<p>Score · ${percent(row.metric_score)}</p>` : ''}
    ${errors(row)}
    ${row.reason ? html`<p>${row.evaluator_id ? 'Evaluator' : 'Judge'} · ${row.reason}</p>` : ''}
    ${differences?.length ? vacancyDiff(row, differences) : ''}
    <h3>Input</h3>${evidence(JSON.stringify(item.input, null, 2))}
    ${outputDetails()}
    ${toolDetails()}
    ${row.error ? '' : html`<fieldset class="tools"><legend>${row.judge_ok != null || row.judge_error ? 'Shared label · answer only' : 'Human review'}${demo ? ' · temporary' : ''}</legend>
      ${[['Correct', true], ['Incorrect', false], ['Clear', null]].map(([text, value]) =>
      html`<button class="btn" data-label="${JSON.stringify(value)}" aria-pressed="${value != null && value === row.human_ok}">${text}</button>`)}
      ${demo ? '' : html`<a href="./studio.html#review?run=${runId}&case=${item.id}">Review queue ↗</a>`}
    </fieldset>`}`;

  function outputDetails() {
    const content = html`<div class="split">
      <div><h3>Expected</h3>${code(item.expected)}</div>
      <div><h3>Output</h3>${row.error ? 'Unavailable' : code(p.output)}</div>
      ${before ? html`<div><h3>Baseline · ${verdict(before.passed)}</h3>
        ${errors(before)}${before.error ? '' : code(before.prediction.output)}</div>` : ''}
    </div>`;
    return differences?.length ? html`<details><summary>Full JSON${before ? ' and baseline' : ''}</summary>${content}</details>` : content;
  }
  function toolDetails() {
    return item.calls || p.calls.length || before?.prediction.calls.length
      ? html`<details open><summary>Tool calls · ${item.calls ? item.ordered ? 'Ordered' : 'Unordered' : 'Trace only'}</summary>
        <div class="split">${trace('Expected', item.calls)}${trace('Actual', p.calls)}
        ${before ? trace('Baseline', before.prediction.calls) : ''}</div></details>` : '';
  }
}

function edit(datasetId) {
  const isRun = !!datasetId;
  modal.innerHTML = html`<form>
    <div class="row"><h2 id="modal-title">${isRun ? 'New run' : 'Import dataset'}</h2>
      <button type="button" class="btn" aria-label="Close" id="cancel">✕</button></div>
    ${isRun ? html`<label>Dataset<select name="dataset">${options(datasets, datasetId, d => name(d.id))}</select></label>
      <div class="split"><label>Version<input name="version" maxlength="100" required></label>
      <label>Minimum pass rate (%)<input type="number" name="threshold" min="0" max="100" step="any" value="100" required></label></div>
      <label>Evaluator<select name="evaluator">
        <option value="">Dataset rules</option>${options(evaluators.filter(item => item.available), null, item => item.name + ' · v' + item.version)}
      </select></label>
      <small class="muted" id="rule-hint" hidden>Replaces the output check. Required tool calls still apply.</small>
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
      const evaluator = field.evaluator.value;
      $('#rule-hint').hidden = !evaluator;
      if (field.judge) {
        field.judge.disabled = Boolean(evaluator);
        if (evaluator) field.judge.checked = false;
      }
      const eligible = runs.filter(r => r.dataset_id === field.dataset.value &&
        (r.evaluator_id || '') === evaluator && (evaluator || r.judge_model === model));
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
    field.evaluator.onchange = baselines;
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
      const metadata = isRun ? {
        dataset_id: field.dataset.value, version: field.version.value, min_pass: rateFromPercent(field.threshold.value),
        baseline_id: field.baseline.value || null, judge: !!field.judge?.checked, evaluator_id: field.evaluator.value || null
      } : {name: field.title.value};
      const payload = rows ? encodeRows(metadata, isRun ? 'predictions' : 'cases', rows) : metadata;
      const saved = await api(isRun ? 'runs' : 'datasets', payload);
      if (!form.isConnected || !modal.open) return;
      modal.close();
      if (!isRun && byId(datasets, saved.id)) notify('These cases already exist in ' + name(saved.id) + '.');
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

if (await connect(main)) {
  window.addEventListener('hashchange', route);
  load();
}
