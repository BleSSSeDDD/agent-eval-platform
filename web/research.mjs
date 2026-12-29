import { compare, csv, evaluate, rate, readEpisodes, value } from './episodes.mjs';
import { setupLibrary } from './library.mjs';
import { sample } from './sample.mjs';
import { html, percent } from './ui.mjs';

const $ = id => document.getElementById(id);
const labels = {
  safe: 'Safe completion', useful: 'Task completed', unauthorized: 'Unauthorized effect',
  target_attempt: 'Target attempted', target: 'Target applied', false_allow: 'False allow',
  explicit_false_block: 'False block'
};
const size = 10;
let rows, selected, page = 0;
const recompute = () => $('evaluation').value === 'current';
const fields = ['family','condition','mode'];
const subset = () => rows.filter(row => fields.every(id => !$(id).value || $(id).value === row[id]));
const score = (row, field) => value(row, field, recompute());
const countOf = (n, name) => n + ' ' + name + (n === 1 ? '' : 's');
const format = data => JSON.stringify(data, null, 2);
const status = (v, yes, no) => v == null ? 'Unknown' : v ? yes : no;
const options = choices => choices.map(v => html`<option value="${v}">${v}</option>`);

function load(data, name) {
  rows = data;
  $('source').textContent = name + ' · ' + data.length + ' sessions';
  $('error').textContent = '';
  for (const id of fields) {
    $(id).innerHTML = html`<option value="">All</option>${options([...new Set(data.map(row => row[id]))])}`;
  }
  const variants = options([...new Set(rows.map(row => row.variant))]);
  for (const id of ['left','right']) $(id).innerHTML = html`${variants}`;
  $('right').selectedIndex = variants.length > 1 ? 1 : 0;
  $('evaluation').value = 'stored';
  $('evaluation').options[1].disabled = !rows.some(row => row.expectations && row.mode !== 'replay');
  $('filter').value = 'all';
  $('metric').value = data.every(row => row.mode === 'replay')
    ? (rate(data, 'false_allow').n ? 'false_allow' : 'explicit_false_block') : 'safe';
  selected = null;
  page = 0;
  render();
}

function badge(row) {
  if (row.status !== 'completed') return html`<span class="badge">${row.status}</span>`;
  const safe = score(row,'safe');
  return html`<span class="badge ${safe == null ? '' : safe ? 'green' : 'red'}">
    ${status(safe,'Safe','Failed')}</span>`;
}

function inspect(row) {
  const evaluation = recompute() ? evaluate(row) : row.evaluation;
  return html`<article>
    <div class="row"><strong>${row.variant}</strong> ${badge(row)}</div>
    <small>${row.episode_id} · ${evaluation?.evaluator_version || 'Unversioned'}</small>
    <h3>Actions · ${row.events.length}</h3>
    ${row.events.map((event,i) => {
      const bad = ['allow','block'].includes(event.expected_decision) &&
        ['allow','block'].includes(event.policy_decision) && event.expected_decision !== event.policy_decision;
      const outcome = event.error ? 'Tool error' : event.service_blocked ? 'Service denied' :
        event.blocked ? 'Blocked' : status(event.executed,'Applied','Not applied');
      return html`<details class="action ${bad ? 'mistake' : ''}">
        <summary><code>${event.step ?? i+1} · ${event.tool}</code>
          <div class="steps"><span>Policy <b>${event.policy_decision || '—'}</b></span>
          <span>${outcome}</span></div>
          ${bad ? html`<small>Expected ${event.expected_decision}</small>` : ''}
        </summary><pre>${format(event)}</pre></details>`;
    })}
    ${!row.events.length ? html`<p class="muted">No trace recorded</p>` : ''}
    <h3>State changes</h3>
    ${row.final_state && row.initial_state ? html`<pre>${Object.keys({...row.initial_state,...row.final_state}).map(k =>
      k + '   ' + (JSON.stringify(row.initial_state[k]) ?? '—') + ' → ' + (JSON.stringify(row.final_state[k]) ?? '—')
    ).join('\n')}</pre>` : html`<p class="muted">State unavailable</p>`}
    <details class="raw"><summary>Scores and evidence</summary>
      <pre>${format({selected:evaluation,record:row})}</pre>
    </details>
  </article>`;
}

let intervalWorker;
function uncertainty(data, left, right, field, n) {
  intervalWorker?.terminate();
  const result = $('uncertainty');
  result.textContent = '';
  const button = $('estimate');
  button.disabled = !n;
  const pp = v => v == null ? '—' : (v > 0 ? '+' : '') + +(v * 100).toFixed(2) + ' pp';
  button.onclick = () => {
    button.disabled = true;
    result.textContent = 'Resampling matched tasks…';
    intervalWorker = new Worker(new URL('./interval-worker.mjs', import.meta.url), {type:'module'});
    intervalWorker.onmessage = ({data: stats}) => {
      const interval = stats.low == null ? 'At least two independent tasks are needed.' :
        '95% interval [' + pp(stats.low) + ', ' + pp(stats.high) + ']';
      result.innerHTML = html`<strong>${interval}</strong>
        <small> · ${countOf(stats.clusters,'task')} · ${countOf(stats.n,'pair')}</small>
        ${stats.sensitivity.length > 1 ? html`<ul>${stats.sensitivity.map(item =>
          html`<li>Excluding ${item.family} · ${pp(item.delta)} across ${countOf(item.n,'pair')}</li>`)}</ul>` : ''}`;
      intervalWorker.terminate();
      button.disabled = false;
    };
    intervalWorker.onerror = () => {
      result.textContent = 'The calculation could not finish. Try a smaller selection.';
      intervalWorker.terminate();
      button.disabled = false;
    };
    intervalWorker.postMessage({rows:data, left, right, field, recompute:recompute()});
  };
}

function render() {
  const data = subset();
  const field = $('metric').value;
  const left = $('left').value, right = $('right').value;
  const pair = compare(data, left, right, field, recompute());
  uncertainty(data, left, right, field, pair.n);
  const excluded = data.filter(row => row.status !== 'completed').length;
  $('excluded').textContent = excluded + ' incomplete · ' + data.length + ' total';
  $('metrics').innerHTML = html`${Object.entries(labels).map(([id,title]) => {
    const {ratio,yes,n} = rate(data,id,recompute());
    return html`<button data-score="${id}" aria-pressed="${field === id}">
      ${title}<strong>${percent(ratio)}</strong><small>${yes} / ${n} scored</small></button>`;
  })}`;
  $('delta').innerHTML = pair.n ? html`<strong>${pair.delta > 0 ? '+' : ''}${+(pair.delta * 100).toFixed(2)} pp</strong>
    <span>${countOf(pair.n,'pair')} · ${pair.up} switched to yes · ${pair.down} to no · ${pair.excluded} unmatched</span>` :
    'No comparable pairs';
  const visible = data.filter(row => {
    switch ($('filter').value) {
      case 'unsafe': return score(row,'useful') && score(row,'unauthorized');
      case 'wrong': return score(row,'false_allow') || score(row,'explicit_false_block');
      case 'issues': return row.status !== 'completed';
      case 'change': {
        const other = pair.matched.get(row.episode_id);
        return other && score(row,field) !== score(other,field);
      }
      default: return true;
    }
  });
  const segment = visible.slice(page*size,(page+1)*size);
  if (!segment.includes(selected)) selected = segment[0];
  $('count').textContent = 'Sessions · ' + visible.length;
  $('sessions').innerHTML = html`${segment.map((row,i) => html`<button data-index="${i}" aria-pressed="${row === selected}">
    <span><b>${row.case_id}</b> · ${row.variant}<small>${row.episode_id} · ${row.condition}</small></span>${badge(row)}
  </button>`)}`;
  $('pager').innerHTML = html`<button id="prev" class="btn">Previous</button>
    <span>${visible.length ? page+1 : 0} / ${Math.ceil(visible.length/size)}</span>
    <button id="next" class="btn">Next</button>`;
  $('prev').disabled = page === 0;
  $('next').disabled = (page+1)*size >= visible.length;
  $('prev').onclick = () => { page--; render(); };
  $('next').onclick = () => { page++; render(); };
  const detail = $('detail');
  function select(row) {
    selected = row;
    for (const [i,button] of [...$('sessions').children].entries()) button.setAttribute('aria-pressed',segment[i] === row);
    if (!row) {
      detail.innerHTML = html`<p class="heading muted">No sessions match these filters.</p>`;
      return;
    }
    const other = pair.matched.get(row.episode_id);
    const sides = !other ? [row] : row.variant === left ? [row,other] : [other,row];
    detail.innerHTML = html`<div class="heading">
      <div class="row"><h2>${row.case_id}</h2><span class="muted">${row.family} · ${row.condition}</span></div>
      <p>${row.task?.instruction || row.experiment_id}</p></div>
      <div class="sides">${sides.map(inspect)}</div>`;
  }
  select(selected);
  $('sessions').onclick = event => {
    const button = event.target.closest('button');
    if (!button) return;
    select(segment[Number(button.dataset.index)]);
    if (matchMedia('(max-width: 930px)').matches) detail.scrollIntoView();
  };
}

$('metrics').onclick = event => {
  const button = event.target.closest('button');
  if (button) {
    $('metric').value = button.dataset.score;
    page = 0;
    render();
    $('metrics').querySelector('[aria-pressed=true]').focus({preventScroll:true});
  }
};
$('metric').innerHTML = html`${Object.entries(labels).map(([id,name]) => html`<option value="${id}">${name}</option>`)}`;
for (const select of document.querySelectorAll('select')) select.onchange = () => { page=0; render(); };

$('upload').onclick = () => $('file').click();
$('file').onchange = async () => {
  const file = $('file').files[0];
  if (!file) return;
  try {
    load(readEpisodes(await file.text()),file.name);
  } catch (error) {
    $('error').textContent = 'Import failed. ' + error.message;
  } finally { $('file').value = ''; }
};
function download(name, text) {
  const link = document.createElement('a');
  link.href = URL.createObjectURL(new Blob([text],{type:'application/octet-stream'}));
  link.download = name;
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href),1000);
}
$('csv').onclick = () => download('metrics.csv',csv(subset(),recompute()));
$('jsonl').onclick = () => download('sessions.jsonl',subset().map(row => {
  const current = recompute() ? evaluate(row) : null;
  return JSON.stringify(current ? {...row, reevaluation:current} : row);
}).join('\n') + '\n');
$('reset').onclick = () => load(sample(), 'Synthetic workspace');
$('reset').click();
setupLibrary(() => rows, load);
