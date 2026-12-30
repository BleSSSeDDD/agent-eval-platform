import {html,percent} from './ui.mjs';
import {canEdit,fetchApi,projectLink} from './access.mjs';

async function digest(value) {
  const bytes = new TextEncoder().encode(JSON.stringify(value));
  const hash = await crypto.subtle.digest('SHA-256',bytes);
  return Array.from(new Uint8Array(hash),n => n.toString(16).padStart(2,'0')).join('');
}

// Compare only like-for-like snapshots. A late vote or a different set of
// paired answers starts a separate series, even with identical denominators.
export async function snapshot(study,pair,title) {
  const report = study.reports.find(r => r.sample === pair.sample && r.track === pair.track && r.metric === pair.metric);
  const votes = new Map(report.rows.map(row => [row.key,row]));
  const rows = [...pair.rows].sort((a,b) => a.key.localeCompare(b.key));
  // Order whole ballots by their first difference. Sorting each card's two
  // votes independently would also merge different patterns of disagreement.
  const difference = rows.map(row => votes.get(row.key)).find(r => r.first !== r.second);
  const swap = study.reviewers === 2 && difference && difference.first > difference.second;
  const labels = rows.map(row => {
    const {first,second,resolved,third} = votes.get(row.key);
    const ballot = swap ? [second,first,resolved] : [first,second,resolved];
    if (third != null) ballot.push(third);
    return [row.key,row.group,row.human,ballot,!['unresolved','unscored'].includes(row.change)];
  });
  const {sample,track,metric,base,candidate,paired,total,counts,deltas} = pair;
  const identity = [study.assignment,study.version,study.phase,study.reviewers,study.tiebreaker,
    sample,track,metric,labels];
  const annotation = annotationInfo(study.annotation);
  if (annotation) identity.push(annotation.id,annotation.revision);
  const cohort = await digest(identity);
  const id = await digest([cohort,base.info.run,candidate.info.run]);
  return {id,cohort,saved:Date.now(),title,phase:study.phase,reviewers:study.reviewers,
    status:comparisonStatus(study,pair),...(annotation && {annotation}),...(study.example && {example:true}),
    sample,track,metric,base,candidate,paired,total,counts,deltas,coverageDropped:pair.coverageDropped};
}

function comparisonStatus(study,pair) {
  if (study.reviewers === 1 || pair.counts?.unresolved || !pair.paired) return 'draft';
  return study.annotation?.status ?? 'final';
}

function annotationInfo(annotation) {
  if (!annotation) return;
  const {id,revision,status,updated} = annotation;
  return {id,revision,status,updated};
}

// Browser saves from before the example flag still carry the bundled demo run IDs.
function example(item) {
  return item.example || [item.base,item.candidate].some(({info}) =>
    /^demo-[12]$/.test(info.run) && info.model === 'demo' &&
    ['Synthetic example','Synthetic assignment'].includes(info.source));
}

// IndexedDB is only used for the static demo, standalone HTML and pre-upgrade saves.
async function transaction(scope,action) {
  const db = await new Promise((resolve,reject) => {
    const open = indexedDB.open('agent-eval-judge-history',1);
    open.onupgradeneeded = () => {
      const table = open.result.createObjectStore('comparisons',{keyPath:['scope','id']});
      table.createIndex('byScope','scope');
    };
    open.onsuccess = () => resolve(open.result);
    open.onerror = () => reject(open.error);
  });
  try {
    return await new Promise((resolve,reject) => {
      const tx = db.transaction('comparisons',action ? 'readwrite' : 'readonly');
      const table = tx.objectStore('comparisons');
      const req = action ? action(table) : table.index('byScope').getAll(scope);
      tx.oncomplete = () => resolve(req.result);
      tx.onabort = () => reject(tx.error);
    });
  } finally { db.close(); }
}

async function request(suffix = '',options) {
  const response = await fetchApi('judge-history'+suffix,options);
  if (!response.ok) {
    const messages = {403:'Your project role cannot perform this action.',
      404:'The comparison is no longer available.',409:'This comparison is already saved.',
      412:'Votes changed. Open Results and choose Refresh votes before saving.',
      422:'Invalid comparison summary. Reopen the original comparison.'};
    throw Error(messages[response.status] || 'Project history is unavailable. Try again.');
  }
  if (response.status !== 204) return response.json();
}

function saveSummary(entry) {
  if (example(entry)) throw Error('Examples cannot be saved in a project.');
  // Whitelist the client fields. The project, author, ID and time come from the server.
  const {cohort,title,phase,reviewers,sample,track,metric,base,candidate,paired,total,counts,deltas,coverageDropped} = entry;
  const annotation = annotationInfo(entry.annotation);
  return request('',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({cohort,title,phase,reviewers,sample,track,metric,base,candidate,paired,total,counts,deltas,coverageDropped,annotation})});
}

function title(info) {
  return info.evaluatorName ? info.evaluatorName + ' v' + info.evaluatorVersion : info.model;
}

function context(item,criterion) {
  const sample = {run:'All answers',random:'Random sample',selected:'Selected cases'}[item.sample];
  const track = item.sample === 'run' && item.track === 'answers' ? '' : item.track;
  return [criterion(item.metric),sample,track,item.phase,
    item.reviewers === 1 ? 'One reviewer · Pilot' : 'Two reviewers',
    item.paired+' / '+item.total+' paired'].filter(Boolean).join(' · ');
}

function state(item) {
  const label = {draft:'Draft',final:'Final'}[item.status] ?? 'Legacy';
  return html`<strong class="${item.status === 'draft' ? 'caution' : ''}">${label}</strong>${item.annotation ? ' · Revision '+item.annotation.revision : ''}`;
}

function validationUrl(project,params) {
  return projectLink('./validation.html',project.id)+'#'+new URLSearchParams(params);
}

function trajectory(items,criterion,project) {
  items.sort((a,b) => a.saved-b.saved);
  const x = items[0];
  const rate = (item,key) => {
    const {delta,interval} = item.deltas[key];
    const pp = value => (value > 0 ? '+' : '') + Number((value*100).toFixed(2));
    return html`<td>${percent(item.candidate[key].rate)}
      <small title="${interval ? '95% CI ' + interval.map(pp).join(' to ') + ' pp' : 'No interval'}">
      ${delta == null ? '—' : pp(delta)+' pp'}</small></td>`;
  };
  return html`<section class="series">
    <h3 title="Series ${x.cohort}">${context(x,criterion)}</h3>
    <div class="scroll"><table aria-label="Saved judge comparisons">
      <thead><tr><th>Comparison</th><th>TPR</th><th>TNR</th><th>Coverage</th></tr></thead>
      <tbody>${items.map(item => html`<tr>
        <td>${project ? html`<a data-history="view" data-id="${item.id}" href="${validationUrl(project,{history:item.id})}">${item.title}</a>` :
          html`<button data-history="view" data-id="${item.id}">${item.title}</button>`}
          <small>${title(item.base.info)} → ${title(item.candidate.info)}</small>
          <small>${state(item)} · ${new Date(item.saved).toLocaleString(undefined,{dateStyle:'short',timeStyle:'short'})}${item.author ? ' · '+item.author : ''}</small></td>
        ${rate(item,'tpr')}${rate(item,'tnr')}
        <td>${percent(item.candidate.coverage.rate)}<small>${item.candidate.coverage.scored} / ${item.candidate.coverage.total}</small></td>
      </tr>`)}</tbody></table></div></section>`;
}

export function historyView(root,criterion,tableView) {
  let project, selected, detail, records = [], generation = 0, legacy = false, more = false;
  let draft;
  const byId = id => root.querySelector('#'+id);
  const index = byId('history-list'), panel = byId('past');
  const status = text => { byId('history-message').textContent = text; };
  const shared = () => project && !legacy;
  const maySave = () => !project || canEdit(project.role);
  const canStore = () => selected && !legacy && maySave() && !selected.study.historical &&
    !(project && (selected.study.example || example(selected.pair)));

  async function readPage(cursor) {
    if (shared()) {
      const suffix = cursor ? '?'+new URLSearchParams({before:cursor.saved,cursor:cursor.id}) : '';
      return request(suffix);
    }
    const scopes = legacy ? [JSON.stringify([project.user ?? null,project.id])] : ['browser'];
    if (legacy && !project.team && project.id === 'default') scopes.push('browser');
    const items = (await Promise.all(scopes.map(scope => transaction(scope)))).flat();
    return {items:items.sort((a,b) => b.saved-a.saved),more:false};
  }

  function list() {
    const series = new Map();
    for (const item of records) {
      // Imported summaries may reuse a cohort across incompatible slices.
      const {cohort,phase,metric,sample,track,reviewers,total,paired,base,counts,annotation} = item;
      const group = JSON.stringify([cohort,phase,metric,sample,track,reviewers,total,paired,
        base.tpr.n,base.tpr.groups,base.tnr.groups,counts.unresolved,annotationInfo(annotation)]);
      if (!series.has(group)) series.set(group,[]);
      series.get(group).push(item);
    }
    byId('older').hidden = !more;
    byId('saved').innerHTML = records.length ? html`<p class="footnote muted">Candidate rates and changes from baseline, grouped by the same labels and paired cases.</p>
      ${[...series.values()].map(items => trajectory(items,criterion,shared() && project))}` :
      html`<p class="footnote muted">${legacy ? 'No earlier comparisons in this browser.' :
        maySave() && !selected ? 'No comparisons saved. Import reviews and compare versions to save a summary.' : 'No comparisons saved.'}</p>`;
  }

  async function refresh(append = false) {
    const current = ++generation;
    byId('older').disabled = true;
    if (!append) {
      records = [];
      byId('saved').textContent = 'Loading comparisons…';
      byId('older').hidden = true;
    }
    try {
      const page = await readPage(records.at(-1));
      if (current !== generation) return;
      records.push(...page.items);
      more = page.more;
      list();
    } catch (error) {
      if (current !== generation) return;
      if (!append) byId('saved').replaceChildren();
      status(shared() ? error.message : 'Browser storage is unavailable. Use Export JSON instead.');
    } finally { if (current === generation) byId('older').disabled = false; }
  }
  byId('older').onclick = () => refresh(true);
  byId('save-name').oninput = event => {
    if (selected) draft = {key:selected.key,name:event.target.value};
  };
  byId('save-history').onsubmit = async event => {
    event.preventDefault();
    const button = byId('store');
    if (root.hidden || index.hidden || button.disabled || !canStore()) return;
    button.disabled = true;
    const current = generation;
    try {
      const {study,pair} = selected;
      const name = byId('save-name').value.trim() || titleFor(pair);
      const entry = await snapshot(study,pair,name);
      if (generation !== current || index.hidden || root.hidden) return;
      if (project) await saveSummary(entry);
      else await transaction('browser',table => table.add({...entry,scope:'browser'}));
      if (generation !== current || index.hidden) return;
      draft = null;
      status(project ? 'Saved in '+project.name+'.' : 'Saved on this device.');
      await refresh();
    } catch (error) {
      if (current === generation && !index.hidden) status(error?.name === 'ConstraintError' ? 'This comparison is already saved.' :
        project && error.name === 'Error' ? error.message : 'Could not save. Use localhost or HTTPS and check storage.');
    } finally { button.disabled = false; }
  };
  function display(item) {
    detail = item;
    index.hidden = true;
    panel.hidden = false;
    status('');
    const canDelete = !shared() || project.role === 'admin' ||
      (project.role === 'editor' && project.user === item.author);
    const describe = ({info}) => [...new Set([title(info),info.model,info.run,info.source].filter(Boolean))].join(' · ');
    const {annotation} = item;
    panel.innerHTML = html`<div class="row heading">
      <button data-history="back">All comparisons</button>
      <div class="tools">
        ${shared() ? html`<button data-history="link">Copy link</button>` : ''}
        ${legacy && maySave() && !example(item) ? html`<button data-history="copy">Copy to project</button>` : ''}
        ${canDelete ? html`<button data-history="delete">Delete</button>` : ''}
      </div></div>
      <div class="saved-info"><h2>${item.title}</h2>
      <p>${context(item,criterion)}</p>
      <p class="muted">${state(item)} · ${shared() ? project.name+' · ' : ''}${new Date(item.saved).toLocaleString()}${item.author ? ' · '+item.author : ''}</p>
      ${annotation && shared() && maySave() ? html`<p>
        <a href="${validationUrl(project,{assignment:annotation.id,revision:annotation.revision})}">Open review revision ${annotation.revision}</a>
        ${annotation.updated == null ? '' : ' · '+new Date(annotation.updated).toLocaleString()}</p>` : ''}
      ${example(item) ? html`<p class="muted">Practice example</p>` : ''}
      <p>Baseline · ${describe(item.base)}</p><p>Candidate · ${describe(item.candidate)}</p></div>
      ${tableView(item)}`;
    panel.querySelector('[data-history=back]').focus();
  }

  async function openLink(key) {
    const current = ++generation;
    index.hidden = true;
    panel.hidden = false;
    panel.innerHTML = html`<div class="row heading"><button data-history="back">All comparisons</button></div>`;
    status('Loading comparison…');
    try {
      if (!shared()) throw Error('Open the project to view this comparison.');
      if (!/^[a-f0-9]{64}$/.test(key)) throw Error('Invalid comparison link.');
      const item = await request('/'+key);
      if (generation === current) display(item);
    } catch (error) {
      if (generation === current) status(error.message);
    }
  }

  root.onclick = async event => {
    const button = event.target.closest('[data-history]');
    if (!button) return;
    const action = button.dataset.history;
    if (action === 'view') {
      // Native links still support new tabs. A normal click preserves the open
      // analysis, including local imports that would be lost on a hash reload.
      if (button.href && (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey)) return;
      event.preventDefault();
      const item = records.find(r => r.id === button.dataset.id);
      if (item) display(item);
      return;
    }
    const item = detail;
    if (action === 'back') {
      if (!records.length) return show();
      index.hidden = false;
      panel.hidden = true;
      detail = null;
      status('');
      root.querySelector('[data-id="'+CSS.escape(item.id)+'"]').focus();
      return;
    }
    if (!item) return;
    if (action === 'link' && shared()) {
      const url = new URL(validationUrl(project,{history:item.id}),location.href).href;
      try {
        await navigator.clipboard.writeText(url);
        if (detail === item) status('Link copied.');
      } catch {
        if (detail !== item) return;
        status('Copy this link ');
        const field = document.createElement('input');
        field.readOnly = true;
        field.setAttribute('aria-label','Comparison link');
        field.value = url;
        byId('history-message').append(field);
        field.select();
      }
      return;
    }
    if (action === 'copy') {
      if (!legacy || !maySave() || !confirm('Share this summary with project '+project.name+'? The browser copy stays on this device.')) return;
      button.disabled = true;
      try {
        await saveSummary(item);
        if (detail !== item) return;
        legacy = false;
        show('Copied to '+project.name+'.');
      } catch (error) {
        if (detail === item) status(error.message);
        button.disabled = false;
      }
      return;
    }
    if (action === 'delete') {
      if (!confirm(shared() ? 'Delete this comparison for everyone in '+project.name+'?' :
        'Delete this saved comparison from this browser?')) return;
      button.disabled = true;
      try {
        if (shared()) await request('/'+item.id,{method:'DELETE'});
        else await transaction(item.scope,table => table.delete([item.scope,item.id]));
        if (detail === item) await show('Comparison deleted.');
      } catch (error) {
        if (detail === item) status(shared() ? error.message : 'Could not delete the comparison.');
        button.disabled = false;
      }
    }
  };
  const titleFor = pair => (title(pair.candidate.info)+' · '+pair.candidate.info.run.slice(0,8)).slice(0,160);
  function show(message = '') {
    if (new URLSearchParams(location.hash.slice(1)).has('history')) {
      history.replaceState(history.state,'',location.pathname+location.search);
    }
    detail = null;
    panel.hidden = true;
    panel.replaceChildren();
    index.hidden = false;
    byId('save-history').hidden = !canStore();
    const current = byId('current-comparison');
    current.textContent = '';
    if (selected && !legacy && maySave()) {
      const {study,pair} = selected;
      if (canStore()) {
        current.innerHTML = html`Current comparison · ${title(pair.base.info)} → ${title(pair.candidate.info)}
          · ${pair.paired} / ${pair.total} paired · ${state({status:comparisonStatus(study,pair),annotation:study.annotation})}`;
      } else {
        current.textContent = study.historical ? 'Past revisions are read-only.' :
          'Practice comparisons stay out of project history. Import reviews to save a comparison.';
      }
    }
    byId('legacy-history').hidden = !project || !maySave();
    byId('legacy-history').textContent = legacy ? 'Project history' : 'Previous browser saves';
    byId('history-location').textContent = legacy ? 'Choose a previous save to copy its summary to '+project.name+'.' :
      project ? 'Project history · '+project.name+'. Shared summaries exclude answers and individual votes.' :
      'Saved in this browser only. No answers or individual votes.';
    status(message);
    return refresh();
  }
  byId('legacy-history').onclick = () => { legacy = !legacy; show(); };
  return (study,pair,session,key) => {
    project = session;
    legacy = false;
    detail = null;
    records = [];
    const source = pair && JSON.stringify([project?.id,study.version,pair.sample,pair.track,
      pair.metric,pair.base.info.run,pair.candidate.info.run]);
    selected = pair ? {study,pair,key:source} : null;
    byId('save-name').value = !pair ? '' : draft?.key === source ? draft.name : titleFor(pair);
    return key == null ? show() : openLink(key);
  };
}
