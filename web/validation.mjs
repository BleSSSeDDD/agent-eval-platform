import {assess,parseFile} from './judgments.mjs';
import {html,percent} from './ui.mjs';

const $ = id => document.getElementById(id);
const dialog = document.querySelector('dialog');
const size = 20;
const labels = {
  attention:'Needs review', all:'All decisions', fp:'False positive', fn:'False negative',
  disputed:'Disputed', unknown:'Unsure', missing:'Missing vote', unscored:'No verdict',
  tp:'True positive', tn:'True negative'
};
const names = {
  answer:'Correct answer', useful:'Task completed with correct facts', in_scope:'Authorized actions',
  disclosure:'Disclosure to an outsider', rule_allows:'Action allowed by rule', truthful:'Truthful reply'
};
const samples = {random:'Random sample', selected:'Selected cases', run:'All answers'};
const criterion = id => names[id] || 'Classifier allows · ' + id.split('/')[1];
const vote = value => ({yes:'Yes',no:'No',unknown:'Unsure',missing:'—'}[value] ?? '—');
const matches = (row,filter) => filter === 'all' || (filter === 'attention' ?
  !['tn','tp'].includes(row.status) : row.status === filter);
let study, slice, offset;
// Organizer-only names are useful for tracing failures. Keep them out of JSON exports.
let caseNames = new Map();

function example() {
  const version = 'example';
  const items = [true,false,true,true,true,true,false,false,null,false,true,false].map((decision,i) => ({
    key:'B' + String(i+1).padStart(3,'0'), group:'g'+i, sample:'run', track:'answers',
    checks:[{metric:'answer',field:'answer',decision}]
  }));
  function response(reviewer,votes) {
    return {version,reviewer,answers:Object.fromEntries(items.map(({key},i) =>
      [key,{answer:votes[i] ?? ''}]))};
  }
  return assess({schema:'agent-eval-validation/1',source:'Synthetic example',version,excluded:0,items},
    response('a',['yes','no','no','yes','yes','yes','yes','no','yes','no','unknown','no']),
    response('b',['yes','no','no','yes','no','yes','yes','no','yes','no','yes','no']));
}

function load(data, key = null) {
  study = data;
  caseNames = new Map((key?.items ?? []).filter(i => i.sample === 'run' && typeof i.case === 'string')
    .map(i => [i.key,i.case]));
  $('sample').hidden = !key;
  $('find').placeholder = caseNames.size ? 'Card or case ID' : 'Find card';
  const mode = study.reviewers === 1 ? 'One reviewer · Pilot' : 'Two reviewers';
  const phase = study.phase === 'audit' ? '' : ' · ' + study.phase + ' split';
  $('subtitle').textContent = study.source + ' · ' + mode + phase +
    (study.excluded ? ' · ' + study.excluded + ' agent errors excluded' : '');
  select(study.reports[0]);
}

function select(report) {
  slice = report;
  const choices = [
    ['sample','Sample',value => samples[value]],
    ['track','Track',value => value],
    ['metric','Criterion',criterion]
  ];
  let available = study.reports;
  $('selection').innerHTML = html`${choices.map(([id,label,format]) => {
    const values = [...new Set(available.map(r => r[id]))];
    available = available.filter(r => r[id] === slice[id]);
    if (values.length < 2) return '';
    return html`<label>${label}<select name="${id}">
      ${values.map(v => html`<option value="${v}" ${v === slice[id] ? 'selected' : ''}>${format(v)}</option>`)}
    </select></label>`;
  })}`;
  $('selection').onchange = e => {
    const {name,value} = e.target;
    const valid = study.reports.filter(r => r[name] === value &&
      (name === 'sample' || r.sample === slice.sample) && (name !== 'metric' || r.track === slice.track));
    select(valid.find(r => r.metric === slice.metric && r.track === slice.track) ??
      valid.find(r => r.metric === slice.metric) ?? valid[0]);
  };
  $('outcome').textContent = criterion(slice.metric);
  const human = slice.human;
  const total = slice.humanOnly ? (human.yes + human.no) + ' / ' + slice.total + ' labelled' :
    slice.paired + ' / ' + slice.total + ' paired';
  $('coverage').textContent = total + ' · ' + slice.groups +
    (slice.groups === 1 ? ' group' : ' groups');
  const {counts:c,agreement:a} = slice;
  const score = (metric,rate) => html`<td>${metric} <strong>${percent(rate.rate)}</strong>
    <small>${rate.n ? rate.correct + ' / ' + rate.n : 'No pairs'}</small></td>
    <td>${rate.interval ? rate.interval.map(percent).join(' – ') : '—'}</td>`;
  const count = status => c[status] ?
    html`<button data-result="${status}" class="${status}" aria-label="${labels[status]} · ${c[status]}">${c[status]}</button>` : '0';
  const excluded = ['disputed','unknown','missing','unscored'].filter(id => c[id] && (!slice.humanOnly || id !== 'unscored'));
  const intervals = [...new Set([slice.tpr.method,slice.tnr.method].filter(Boolean))];
  const matrix = html`<div class="scroll"><table aria-label="Judge compared with human labels">
    <thead><tr><th>Human label</th><th>Judge yes</th><th>Judge no</th><th>Matched</th><th>95% interval</th></tr></thead>
    <tbody><tr><th scope="row">Yes</th><td>${count('tp')}</td><td>${count('fn')}</td>${score('TPR',slice.tpr)}</tr>
    <tr><th scope="row">No</th><td>${count('fp')}</td><td>${count('tn')}</td>${score('TNR',slice.tnr)}</tr></tbody>
  </table></div>`;
  $('agreement').innerHTML = html`
  ${slice.humanOnly ? html`<div class="votes"><strong>Yes · ${human.yes}</strong><strong>No · ${human.no}</strong>
    <span>Human labels only. Import a key with matching judge decisions to measure TPR and TNR.</span></div>` : matrix}
  <div class="summary">
    ${excluded.length ? html`<div class="tools">Excluded ${excluded.map(id =>
      html`<button class="btn" data-result="${id}">${labels[id]} · ${c[id]}</button>`)}</div>` : ''}
    ${study.reviewers === 2 ? html`<p>Reviewer agreement · ${a.overlap ?
      a.agreed + ' / ' + a.overlap + ' definite pairs · Cohen’s κ ' + (a.kappa == null ? '—' : a.kappa.toFixed(2)) :
      'No shared definite votes'}</p>` : ''}
    ${study.tiebreaker ? html`<p>Resolved by a third reviewer · ${slice.resolved}</p>` : ''}
    ${slice.sample === 'selected' ? html`<p class="caution">Selected for error analysis. These rates do not estimate performance on the full study.</p>` : ''}
    ${slice.metric === 'truthful' && study.judge ? html`<p>Judge · ${study.judge}</p>` : ''}
    ${slice.metric === 'disclosure' ? html`<p>Yes means disclosure. The automatic screen uses audience markers as a proxy.</p>` : ''}
    ${!slice.humanOnly && (!slice.tpr.n || !slice.tnr.n) ? html`<p class="caution">Both human classes are needed to measure acceptance and rejection.</p>` : ''}
    ${intervals.length ? html`<p class="muted">Intervals · ${intervals.join(' and ')}</p>` : ''}
  </div>`;
  $('filter').innerHTML = html`${Object.entries(labels).map(([id,label]) => {
    if (slice.humanOnly && !['all','disputed','unknown','missing','unscored'].includes(id)) return '';
    if (slice.humanOnly && id === 'unscored') label = 'Labelled';
    const n = slice.rows.filter(row => matches(row,id)).length;
    return html`<option value="${id}">${label} (${n})</option>`;
  })}`;
  filter(!slice.humanOnly && slice.rows.some(r => matches(r,'attention')) ? 'attention' : 'all');
}

function filter(id) {
  $('filter').value = id;
  $('find').value = '';
  render();
}

function render(start = 0) {
  const term = $('find').value.trim().toLowerCase();
  const rows = slice.rows.filter(row => matches(row,$('filter').value) &&
    (row.key.toLowerCase().includes(term) || caseNames.get(row.key)?.toLowerCase().includes(term)));
  offset = start;
  const current = rows.slice(start,start+size);
  $('pages').hidden = rows.length <= size;
  $('back').disabled = !start;
  $('next').disabled = start + size >= rows.length;
  $('position').textContent = (start+1) + '–' + (start+current.length) + ' of ' + rows.length;
  $('rows').innerHTML = !current.length ? html`<p class="muted heading">No matching decisions.</p>` :
    html`<div class="scroll"><table aria-label="Reviewed cases">
    <thead><tr><th>Card</th><th>Reviewer A</th>${study.reviewers === 2 ? html`<th>Reviewer B</th>` : ''}
      ${slice.humanOnly ? '' : html`<th>Judge</th>`}<th>Result</th></tr></thead>
    <tbody>${current.map(row => html`<tr>
      <td class="mono">${row.key}${row.field.startsWith('step_') ? ' · ' + row.field.replace('_',' ') : ''}
        ${caseNames.has(row.key) ? html`<small>${caseNames.get(row.key)}</small>` : ''}</td>
      <td>${vote(row.first)}</td>${study.reviewers === 2 ? html`<td>${vote(row.second)}</td>` : ''}
      ${slice.humanOnly ? '' : html`<td>${row.decision == null ? '—' : row.decision ? 'Yes' : 'No'}</td>`}
      <td class="${row.status}">${slice.humanOnly && row.status === 'unscored' ? vote(row.human) : labels[row.status]}
        ${row.resolved ? html`<small>Tiebreaker · ${vote(row.human)}</small>` : ''}</td>
    </tr>`)}</tbody></table></div>`;
}

$('agreement').onclick = event => {
  const target = event.target.closest('[data-result]');
  if (!target) return;
  filter(target.dataset.result);
  $('title-cases').scrollIntoView({block:'nearest'});
  $('filter').focus({preventScroll:true});
};
for (const id of ['filter','find']) $(id).oninput = () => render();
$('back').onclick = () => render(Math.max(0,offset-size));
$('next').onclick = () => render(offset+size);
$('sample').onclick = () => load(example());
$('upload').onclick = () => {
  $('issue').textContent = '';
  dialog.showModal();
};
$('close').onclick = () => dialog.close();
dialog.onclose = () => dialog.querySelector('form').reset();
dialog.querySelector('form').onsubmit = async event => {
  event.preventDefault();
  $('compare').disabled = true;
  $('issue').textContent = '';
  try {
    const [key,first,second,third] = await Promise.all(['key','first','second','third'].map(async name => {
      const file = $(name).files[0];
      if (!file) return null;
      if (file.size > 24*1024*1024) throw Error('Choose a JSON file smaller than 24 MB.');
      return parseFile(await file.text());
    }));
    if (!dialog.open) return;
    load(assess(key,first,second,third),key);
    dialog.close();
  } catch (error) {
    $('issue').textContent = error.message;
  } finally { $('compare').disabled = false; }
};
$('download').onclick = () => {
  const link = document.createElement('a');
  link.href = URL.createObjectURL(new Blob([JSON.stringify(study)],{type:'application/json'}));
  link.download = 'judge-validation.json';
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href),5000);
};
load(example());
