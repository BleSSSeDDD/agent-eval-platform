import {assess,parseFile} from './judgments.mjs';
import {compareJudges,linkJudge,versionName} from './judge-compare.mjs';
import {arbitration,comparisonTable,comparedRows} from './judge-view.mjs';
import {html,percent} from './ui.mjs';
import {connect,fetchApi,projectSession} from './access.mjs';
import {historyView} from './judge-history.mjs';
import {errorGroups,errorTable} from './error-analysis.mjs';

const $ = id => document.getElementById(id);
const dialog = $('import-dialog');
const judgeDialog = $('judge-dialog');
const size = 20;
let view = 'scores', groups = [], drill, assignment, runs;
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
const openHistory = historyView($('history-view'),criterion,comparisonTable);
const vote = value => ({yes:'Yes',no:'No',unknown:'Unsure',missing:'—'}[value] ?? '—');
const changes = {
  changed:'Changed decisions', all:'All cases', fixed:'Fixed', regressed:'Regressed',
  unchanged:'Unchanged', unscored:'No verdict', unresolved:'Unresolved label'
};
function matches(row,filter) {
  if (filter === 'all') return true;
  if (row.change) {
    if (filter === 'changed') return ['fixed','regressed'].includes(row.change);
    if (filter === 'unscored') return row.left === null || row.right === null;
    return row.change === filter;
  }
  if (filter === 'attention') return !['tn','tp'].includes(row.status);
  if (filter === 'unscored' && !slice.humanOnly) return row.decision === null;
  return row.status === filter;
}
let study, slice, offset, subtitle;
let original, judges, pending, comparison, baseIndex, candidateIndex;
// Organizer-only names are useful for tracing failures. Keep them out of JSON exports.
let caseNames = new Map();

function example() {
  const version = 'example';
  const items = [true,false,true,true,true,true,false,false,null,false,true,false].map((decision,i) => ({
    key:'B' + String(i+1).padStart(3,'0'), group:'g'+i, sample:'run', track:'answers',
    category:['Retrieval','Calculation','Tool use'][i%3],
    checks:[{metric:'answer',field:'answer',decision}]
  }));
  function response(reviewer,votes) {
    return {version,reviewer,answers:Object.fromEntries(items.map(({key},i) =>
      [key,{answer:votes[i] ?? ''}]))};
  }
  function key(revision,items) {
    return {schema:'agent-eval-validation/1',source:'Synthetic example',version,excluded:0,
      assignment:'synthetic-example',judgeInfo:{run:'demo-'+revision,model:'demo',
        evaluatorName:'Answer quality',evaluatorId:'eval-'+revision,evaluatorVersion:revision},
      items:items.map(item => ({...item,case:'sample-'+item.key}))};
  }
  const first = key(1,items);
  const next = key(2,items.map((item,i) => ({...item,checks:[{...item.checks[0],
    decision:[2,6,9].includes(i) ? !item.checks[0].decision : item.checks[0].decision
  }]})));
  const data = assess(first,
    response('a',['yes','no','no','yes','yes','yes','yes','no','yes','no','unknown','no']),
    response('b',['yes','no','no','yes','no','yes','yes','no','yes','no','yes','no']));
  load(data,first,next);
}

function load(data, key, sample = null) {
  const versions = [];
  if (key.assignment && key.judgeInfo) versions.push(linkJudge(key,key));
  if (sample) versions.push(linkJudge(key,sample));
  study = data;
  if (sample) study.example = true;
  original = key;
  judges = versions;
  comparison = null;
  baseIndex = 0;
  candidateIndex = 1;
  caseNames = new Map((sample ? [] : key.items).filter(i => i.sample === 'run' && typeof i.case === 'string')
    .map(i => [i.key,i.case]));
  $('sample').hidden = !!sample || !!assignment;
  $('add-judge').hidden = !!sample;
  $('find').placeholder = caseNames.size ? 'Card or case ID' : 'Find card';
  const mode = study.reviewers === 1 ? 'One reviewer · Pilot' : 'Two reviewers';
  const phase = study.phase === 'audit' ? '' : ' · ' + study.phase + ' split';
  const source = !sample && study.judgeInfo ? versionName(study.judgeInfo) : study.source;
  subtitle = source + ' · ' + mode + phase +
    (study.excluded ? ' · ' + study.excluded + ' agent errors excluded' : '');
  view = 'scores';
  select(study.reports[0]);
}

function openView(name,record = null) {
  if (name !== 'history' && !$('history-view').hidden && location.hash.startsWith('#history=')) {
    history.replaceState(null,'',location.pathname+location.search);
  }
  view = name;
  for (const button of document.querySelectorAll('[data-view]')) {
    button.setAttribute('aria-pressed',String(name === button.dataset.view));
  }
  $('analysis-view').hidden = name === 'history';
  $('history-view').hidden = name !== 'history';
  $('scores-view').hidden = name !== 'scores';
  $('errors-view').hidden = name !== 'errors';
  $('subtitle').hidden = name === 'history';
  $('versions').hidden = (name === 'history' && study.example) ||
    !original.assignment || !study.reports.some(r => ['answer','truthful'].includes(r.metric));
  $('annotation').hidden = name === 'history' || !study.annotation;
  $('revision-issue').hidden = true;
  $('download').hidden = name === 'history';
  $('versions').textContent = comparison && name !== 'history' ? 'Review summary' : 'Compare versions';
  if (name === 'history') {
    openHistory(study,comparison,projectSession(),record);
  }
  if (name !== 'errors' && drill) clearDrill();
}

for (const button of document.querySelectorAll('[data-view]')) {
  button.onclick = () => openView(button.dataset.view);
}

function breakdown() {
  const reports = study.reports.filter(r => r.sample === slice.sample && r.track === slice.track);
  groups = errorGroups(reports,comparison);
  const describe = ({info}) => [versionName(info),info.evaluatorName && info.model].filter(Boolean).join(' · ');
  const models = comparison ? {base:describe(comparison.base), candidate:describe(comparison.candidate)} :
    {judge:study.judgeInfo ? describe({info:study.judgeInfo}) : study.source};
  $('error-source').textContent = comparison ? criterion(slice.metric) + ' · Shared verdicts' : models.judge;
  $('breakdown').innerHTML = errorTable(groups,models,criterion);
}

function clearDrill() {
  drill = null;
  $('clear-group').hidden = true;
  $('filter').hidden = false;
  render();
}
$('clear-group').onclick = () => {
  clearDrill();
  $('filter').focus();
};
$('breakdown').onclick = event => {
  const button = event.target.closest('button[data-type]');
  if (!button) return;
  const entry = groups[Number(button.dataset.index)], type = button.dataset.type;
  if (slice.metric !== entry.metric) select(study.reports.find(r =>
    r.sample === slice.sample && r.track === slice.track && r.metric === entry.metric));
  const field = {judge:'status',base:'before',candidate:'after'}[entry.side];
  drill = row => row.category === entry.category && row[field] === type &&
    !['unresolved','unscored'].includes(row.change);
  $('clear-group').textContent = [entry.category,entry.side,labels[type]].join(' · ')+' ×';
  $('clear-group').setAttribute('aria-label','Clear filter · '+$('clear-group').textContent);
  $('clear-group').hidden = false;
  $('filter').hidden = true;
  filter('all');
  $('clear-group').focus({preventScroll:true});
  $('title-cases').scrollIntoView({block:'nearest'});
};

function select(report, compare = !!comparison) {
  drill = null;
  $('clear-group').hidden = true;
  $('filter').hidden = false;
  slice = report;
  comparison = compare ? compareJudges(slice,judges[baseIndex],judges[candidateIndex]) : null;
  $('subtitle').textContent = (comparison && original.source !== 'Synthetic example' ? 'Labels from ' : '') + subtitle;
  breakdown();
  openView(view === 'history' ? 'scores' : view);
  $('pair').hidden = !comparison;
  const choices = [
    ['sample','Sample',value => samples[value]],
    ['track','Track',value => value],
    ['metric','Criterion',criterion]
  ];
  let available = comparison ? study.reports.filter(r => r.metric === slice.metric) : study.reports;
  $('selection').innerHTML = html`${choices.map(([id,label,format]) => {
    if (comparison && id === 'metric') return '';
    const values = [...new Set(available.map(r => r[id]))];
    available = available.filter(r => r[id] === slice[id]);
    if (values.length < 2) return '';
    return html`<label>${label}<select name="${id}">
      ${values.map(v => html`<option value="${v}" ${v === slice[id] ? 'selected' : ''}>${format(v)}</option>`)}
    </select></label>`;
  })}`;
  $('selection').onchange = e => {
    const {name,value} = e.target;
    const valid = study.reports.filter(r => (!comparison || r.metric === slice.metric) && r[name] === value &&
      (name === 'sample' || r.sample === slice.sample) && (name !== 'metric' || r.track === slice.track));
    select(valid.find(r => r.metric === slice.metric && r.track === slice.track) ??
      valid.find(r => r.metric === slice.metric) ?? valid[0]);
  };
  $('outcome').textContent = criterion(slice.metric);
  if (comparison) return showComparison();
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
  const excluded = ['disputed','unknown','missing'].filter(id => c[id]);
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
    ${excluded.length || (!slice.humanOnly && slice.noVerdict) ? html`<div class="tools">Check
      ${excluded.map(id => html`<button class="btn" data-result="${id}">${labels[id]} · ${c[id]}</button>`)}
      ${!slice.humanOnly && slice.noVerdict ? html`<button class="btn" data-result="unscored">No verdict · ${slice.noVerdict}</button>` : ''}
    </div>` : ''}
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
  setFilters(slice.rows,labels,!slice.humanOnly && slice.rows.some(r => matches(r,'attention')) ? 'attention' : 'all');
}

function setFilters(rows,options,initial) {
  $('filter').innerHTML = html`${Object.entries(options).map(([id,label]) => {
    if (!comparison && slice.humanOnly && !['all','disputed','unknown','missing','unscored'].includes(id)) return '';
    if (!comparison && slice.humanOnly && id === 'unscored') label = 'Labelled';
    const n = rows.filter(row => matches(row,id)).length;
    return html`<option value="${id}">${label} (${n})</option>`;
  })}`;
  filter(initial);
}

function filter(id) {
  $('filter').value = id;
  $('find').value = '';
  render();
}

function render(start = 0) {
  const term = $('find').value.trim().toLowerCase();
  const rows = (comparison ?? slice).rows.filter(row => (!drill || drill(row)) && matches(row,$('filter').value) &&
    (row.key.toLowerCase().includes(term) || caseNames.get(row.key)?.toLowerCase().includes(term)));
  offset = start;
  const current = rows.slice(start,start+size);
  $('pages').hidden = rows.length <= size;
  $('back').disabled = !start;
  $('next').disabled = start + size >= rows.length;
  $('position').textContent = (start+1) + '–' + (start+current.length) + ' of ' + rows.length;
  $('rows').innerHTML = !current.length ? html`<p class="muted heading">No matching decisions.</p>` :
    comparison ? comparedRows(current,caseNames,changes,labels) : html`<div class="scroll"><table aria-label="Reviewed cases">
    <thead><tr><th>Card</th><th>Reviewer A</th>${study.reviewers === 2 ? html`<th>Reviewer B</th>` : ''}
      ${slice.humanOnly ? '' : html`<th>Judge</th>`}<th>Result</th></tr></thead>
    <tbody>${current.map(row => html`<tr>
      <td class="mono">${row.key}${row.field.startsWith('step_') ? ' · ' + row.field.replace('_',' ') : ''}
        ${caseNames.has(row.key) ? html`<small>${caseNames.get(row.key)}</small>` : ''}</td>
      <td>${vote(row.first)}</td>${study.reviewers === 2 ? html`<td>${vote(row.second)}</td>` : ''}
      ${slice.humanOnly ? '' : html`<td>${row.decision == null ? '—' : row.decision ? 'Yes' : 'No'}</td>`}
      <td class="${row.status}">${slice.humanOnly && row.status === 'unscored' ? vote(row.human) : labels[row.status]}
        ${arbitration(row)}</td>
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
function turnPage(start) {
  render(start);
  $('title-cases').focus({preventScroll:true});
  $('title-cases').parentElement.scrollIntoView({block:'start'});
}
$('back').onclick = () => turnPage(Math.max(0,offset-size));
$('next').onclick = () => turnPage(offset+size);
$('sample').onclick = example;
$('upload').onclick = () => {
  $('issue').textContent = '';
  dialog.showModal();
};
$('close').onclick = () => dialog.close();
dialog.onclose = () => dialog.querySelector('form').reset();
async function readFile(file) {
  if (file.size > 24*1024*1024) throw Error('Choose a JSON file smaller than 24 MB.');
  const data = parseFile(await file.text());
  if (!data || typeof data !== 'object' || Array.isArray(data)) {
    throw Error('Expected a JSON object in ' + file.name + '. Check the selected file.');
  }
  return data;
}
dialog.querySelector('form').onsubmit = async event => {
  event.preventDefault();
  $('compare').disabled = true;
  $('issue').textContent = '';
  try {
    const [key,first,second,third] = await Promise.all(['key','first','second','third'].map(async name => {
      const file = $(name).files[0];
      return file ? readFile(file) : null;
    }));
    if (!dialog.open) return;
    load(assess(key,first,second,third),key);
    dialog.close();
  } catch (error) {
    $('issue').textContent = error.message;
  } finally { $('compare').disabled = false; }
};
function revisionError(message) {
  $('revision-issue').textContent = message;
  $('revision-issue').hidden = false;
}

$('download').onclick = async () => {
  // Capture the same pair and error breakdown even if the user changes
  // versions while the server is checking the annotation revision.
  const report = {...study,...(comparison && {comparison}),
    errorAnalysis:{sample:slice.sample,track:slice.track,groups}};
  if (study.annotation && !study.historical) {
    const target = study;
    $('download').disabled = true;
    try {
      const current = await request('assignments/'+assignment+'/validation');
      if (target !== study || view === 'history') return;
      if (current.revision !== target.annotation.revision) {
        return revisionError('New votes are available. Refresh votes before exporting.');
      }
    } catch (issue) {
      return revisionError(issue.message);
    } finally { $('download').disabled = false; }
  }
  const link = document.createElement('a');
  link.href = URL.createObjectURL(new Blob([JSON.stringify(report)],{type:'application/json'}));
  link.download = report.comparison ? 'judge-comparison.json' : 'judge-validation.json';
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href),5000);
};

function showComparison() {
  const versions = judges.map((j,i) => html`<option value="${i}">${versionName(j.info)}</option>`);
  for (const [id,i] of [['baseline',baseIndex],['candidate',candidateIndex]]) {
    $(id).innerHTML = html`${versions}`;
    $(id).value = String(i);
    const info = judges[i].info;
    $(id).title = [...new Set([info.source,info.model,info.run].filter(Boolean))].join(' · ');
  }
  const {counts,paired,total,rows} = comparison;
  $('coverage').textContent = paired + ' / ' + total + ' paired with human labels';
  $('agreement').innerHTML = comparisonTable(comparison);
  setFilters(rows,changes,counts.fixed || counts.regressed ? 'changed' : 'all');
}

$('baseline').onchange = e => {
  const i = Number(e.target.value);
  if (candidateIndex === i) candidateIndex = baseIndex;
  baseIndex = i;
  select(slice);
};
$('candidate').onchange = e => {
  const i = Number(e.target.value);
  if (baseIndex === i) baseIndex = candidateIndex;
  candidateIndex = i;
  select(slice);
};

function startComparison() {
  const metric = judges[baseIndex].metric;
  const valid = study.reports.filter(r => r.metric === metric);
  const target = valid.find(r => r.sample === slice.sample && r.track === slice.track) ?? valid[0];
  select(target,true);
}

function listJudges() {
  $('judges').innerHTML = html`${pending.map((j,i) => html`<li>
    <span>${versionName(j.info)}</span>
    ${i < judges.length ? '' : html`<button type="button" class="btn" data-remove="${i}">Remove</button>`}
  </li>`)}`;
  $('show-comparison').disabled = pending.length < 2 || pending.length === judges.length;
  if (runs) runOptions();
}
function addVersions() {
  runs = null;
  pending = judges.slice();
  $('judge-issue').textContent = '';
  $('more-keys').disabled = false;
  judgeDialog.querySelector('form').reset();
  listJudges();
  judgeDialog.showModal();
  if (assignment) loadRuns(pending);
}
$('versions').onclick = () => {
  if (view === 'history' && comparison) return openView('scores');
  openView('scores');
  if (comparison) {
    comparison = null;
    select(slice);
  } else if (judges.length > 1) startComparison();
  else addVersions();
};
$('add-judge').onclick = addVersions;
$('cancel-judges').onclick = () => judgeDialog.close();
judgeDialog.onclose = () => { pending = null; };
$('judges').onclick = event => {
  const index = event.target.dataset.remove;
  if (index === undefined || $('more-keys').disabled) return;
  $('judge-issue').textContent = '';
  pending.splice(Number(index),1);
  listJudges();
};
async function addKeys(sources) {
  const session = pending;
  $('more-keys').disabled = true;
  $('link-run').disabled = true;
  $('confirm-criterion').checked = false;
  $('judge-issue').textContent = '';
  $('show-comparison').disabled = true;
  try {
    const next = session.slice();
    for (const read of sources) {
      const linked = linkJudge(original,await read());
      if (next.some(j => j.info.run === linked.info.run)) throw Error('This run is already in the comparison.');
      next.push(linked);
    }
    if (pending === session && judgeDialog.open) session.push(...next.slice(session.length));
  } catch (error) {
    if (pending === session) $('judge-issue').textContent = error.message;
  } finally {
    if (pending === session) {
      $('more-keys').disabled = false;
      listJudges();
    }
  }
};
$('more-keys').onchange = event => {
  const files = Array.from(event.target.files);
  event.target.value = '';
  if (files.length) addKeys(files.map(file => () => readFile(file)));
};
judgeDialog.querySelector('form').onsubmit = event => {
  event.preventDefault();
  if ($('show-comparison').disabled) return;
  candidateIndex = Math.max(1,judges.length);
  judges = pending;
  judgeDialog.close();
  startComparison();
};

async function request(path) {
  const response = await fetchApi(path);
  const result = await response.json();
  if (!response.ok) throw Error(typeof result.detail === 'string' ? result.detail : 'Could not load the review.');
  return result;
}

function runOptions() {
  const select = $('project-run');
  const choices = runs.filter(r => (r.judge_model || r.evaluator_id) &&
    !pending.some(j => j.info.run === r.id));
  select.replaceChildren(...choices.map(r => new Option(
    [r.version,r.evaluator_name ? r.evaluator_name+' v'+r.evaluator_version : r.judge_model,r.id.slice(0,8)].join(' · '),r.id)));
  if (!choices.length) select.add(new Option('No additional judged runs',''));
  $('link-run').disabled = !choices.length || $('more-keys').disabled;
}

async function loadRuns(session) {
  $('project-judges').hidden = false;
  $('link-run').disabled = true;
  const select = $('project-run');
  select.replaceChildren(new Option('Loading runs…',''));
  try {
    const data = await request('runs');
    if (pending !== session) return;
    runs = data;
    runOptions();
  } catch {
    if (pending === session) select.replaceChildren(new Option('Could not load runs',''));
  }
}
$('link-run').onclick = () => {
  const id = $('project-run').value;
  if (assignment && id) addKeys([() => request('assignments/'+assignment+'/judges/'+encodeURIComponent(id))]);
};

function displayRevision(data,pinned) {
  const {organizer,first,second,third,revision,updated,status,revisions,latest} = data;
  const next = assess(organizer,first,second,third);
  next.annotation = {id:assignment,revision,status,updated};
  next.historical = pinned;
  if (!study) load(next,organizer);
  else {
    // The cards and linked judge decisions are fixed for this assignment.
    // Change only the votes, keeping the organizer's chosen pair and order.
    if (study.version !== next.version || study.assignment !== next.assignment) {
      throw Error('The review deck changed. Reload this page.');
    }
    study = next;
    select(study.reports[0]);
  }
  $('revision').replaceChildren(...revisions.slice().reverse().map(n =>
    new Option('v'+n+(n === latest ? ' · Latest' : ''),String(n))));
  $('revision').value = String(revision);
  $('revision-state').textContent = [status === 'final' ? 'Final' : 'Draft',
    pinned ? 'Saved version' : '',updated ? new Date(updated).toLocaleString() : ''].filter(Boolean).join(' · ');
  $('latest').textContent = pinned ? 'Use latest votes' : 'Refresh votes';
}

function getRevision(number) {
  return request('assignments/'+assignment+'/validation'+(number == null ? '' : '?revision='+number));
}

async function updateRevision(number) {
  const main = document.querySelector('main');
  main.inert = true;
  try {
    const data = await getRevision(number);
    displayRevision(data,number != null);
    const hash = new URLSearchParams({assignment});
    if (number != null) hash.set('revision',String(number));
    history.replaceState(null,'','#'+hash);
  } catch (error) {
    $('revision').value = String(study.annotation.revision);
    revisionError(error.message);
  } finally { main.inert = false; }
}
$('revision').onchange = event => {
  const select = event.target;
  updateRevision(select.selectedIndex === 0 ? null : Number(select.value));
};
$('latest').onclick = () => updateRevision(null);

async function start() {
  const main = document.querySelector('main');
  const params = new URLSearchParams(location.hash.slice(1));
  const code = params.get('assignment');
  const demo = document.documentElement.hasAttribute('data-demo');
  if (demo) {
    const instructions = document.querySelector('.setup');
    instructions.innerHTML = html`<summary>Try a blind review</summary>
      <p>Open <a href="./studio.html#assignments">Review assignments</a> to rate synthetic answers or resolve a dispute. Votes stay in this tab.</p>`;
  }
  if (demo && code === 'exercise') {
    const {exampleResults} = await import('./assignment-example.mjs');
    const {first,next,ballots} = exampleResults();
    load(assess(first,...ballots),first,next);
    return;
  }
  if (location.protocol === 'file:' || demo) {
    example();
    return;
  }
  main.inert = true;
  try {
    if (!await connect(main)) return;
    if (code === null) {
      example();
      if (params.has('history')) {
        const key = params.get('history');
        if (!/^[a-f0-9]{64}$/.test(key)) throw Error('Invalid comparison link.');
        openView('history',key);
      }
      return;
    }
    const version = params.get('revision');
    if (!/^[\w.-]{1,96}$/.test(code) || (version !== null && !/^\d{1,16}$/.test(version))) {
      throw Error('Invalid assignment link.');
    }
    assignment = code;
    $('upload').hidden = true;
    displayRevision(await getRevision(version),version !== null);
  } catch (error) {
    main.innerHTML = html`<section class="empty"><h1>Review unavailable</h1>
      <p role="alert">${error.message}</p><a class="btn" href="./studio.html#assignments">Assignments</a></section>`;
  } finally { main.inert = false; }
}
window.addEventListener('hashchange',() => location.reload());
start();
