import {html,percent} from './ui.mjs';
import {canEdit,fetchApi} from './access.mjs';

async function digest(value) {
  const bytes = new TextEncoder().encode(JSON.stringify(value));
  const hash = await crypto.subtle.digest('SHA-256',bytes);
  return Array.from(new Uint8Array(hash),n => n.toString(16).padStart(2,'0')).join('');
}

// Compare only like-for-like snapshots. A late vote or a different set of
// paired answers starts a separate series, even with identical denominators.
export async function snapshot(study,pair,title) {
  const report = study.reports.find(r => r.sample === pair.sample && r.track === pair.track && r.metric === pair.metric);
  const votes = new Map(report.rows.map(r => [r.key,[r.first,r.second,r.resolved]]));
  const labels = pair.rows.map(row => [row.key,row.group,row.human,votes.get(row.key),
    !['unresolved','unscored'].includes(row.change)]).sort(([a],[b]) => a.localeCompare(b));
  const {sample,track,metric,base,candidate,paired,total,counts,deltas} = pair;
  const cohort = await digest([study.assignment,study.version,study.phase,study.reviewers,study.tiebreaker,
    sample,track,metric,labels]);
  const id = await digest([cohort,base.info.run,candidate.info.run]);
  return {id,cohort,saved:Date.now(),title,phase:study.phase,reviewers:study.reviewers,
    sample,track,metric,base,candidate,paired,total,counts,deltas,coverageDropped:pair.coverageDropped};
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
      422:'Invalid comparison summary. Reopen the original comparison.'};
    throw Error(messages[response.status] || 'Project history is unavailable. Try again.');
  }
  if (response.status !== 204) return response.json();
}

function saveSummary(entry) {
  // Whitelist the client fields. The project, author, ID and time come from the server.
  const {cohort,title,phase,reviewers,sample,track,metric,base,candidate,paired,total,counts,deltas,coverageDropped} = entry;
  return request('',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({cohort,title,phase,reviewers,sample,track,metric,base,candidate,paired,total,counts,deltas,coverageDropped})});
}

function title(info) {
  return info.evaluatorName ? info.evaluatorName + ' v' + info.evaluatorVersion : info.model;
}

function trajectory(items,criterion) {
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
    <h3 title="Series ${x.cohort}">${criterion(x.metric)}${x.sample === 'run' ? '' : ' · '+x.track+' · '+x.sample+' · '+x.phase} · ${x.paired} / ${x.total} paired${x.reviewers === 1 ? ' · Pilot' : ''}</h3>
    <div class="scroll"><table aria-label="Saved judge comparisons">
      <thead><tr><th>Comparison</th><th>TPR</th><th>TNR</th><th>Coverage</th></tr></thead>
      <tbody>${items.map(item => html`<tr>
        <td><button data-history="view" data-id="${item.id}">${item.title}</button>
          <small>${title(item.base.info)} → ${title(item.candidate.info)}</small>
          <small>${new Date(item.saved).toLocaleString(undefined,{dateStyle:'short',timeStyle:'short'})}${item.author ? ' · '+item.author : ''}</small></td>
        ${rate(item,'tpr')}${rate(item,'tnr')}
        <td>${percent(item.candidate.coverage.rate)}<small>${item.candidate.coverage.scored} / ${item.candidate.coverage.total}</small></td>
      </tr>`)}</tbody></table></div></section>`;
}

export function historyView(root,criterion,tableView) {
  let project, selected, records = [], generation = 0, legacy = false, more = false;
  const byId = id => root.querySelector('#'+id);
  const status = text => { byId('history-message').textContent = text; };
  const shared = () => project && !legacy;
  const maySave = () => !project || canEdit(project.role);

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
      if (!series.has(item.cohort)) series.set(item.cohort,[]);
      series.get(item.cohort).push(item);
    }
    byId('past').hidden = true;
    byId('saved').hidden = false;
    byId('older').hidden = !more;
    byId('saved').innerHTML = records.length ? html`<p class="footnote muted">Candidate rates and changes from baseline, grouped by the same labels and paired cases.</p>
      ${[...series.values()].map(items => trajectory(items,criterion))}` :
      html`<p class="footnote muted">${legacy ? 'No earlier comparisons in this browser.' :
        maySave() ? 'No comparisons saved. Choose Compare versions, then save a comparison here.' : 'No comparisons saved.'}</p>`;
  }

  async function refresh(append = false) {
    const current = ++generation;
    byId('older').disabled = true;
    if (!append) {
      records = [];
      byId('saved').textContent = 'Loading comparisons…';
      byId('saved').hidden = false;
      byId('past').replaceChildren();
      byId('past').hidden = byId('older').hidden = true;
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
  byId('save-history').onsubmit = async event => {
    event.preventDefault();
    const button = byId('store');
    if (!selected || button.disabled || !maySave() || legacy) return;
    button.disabled = true;
    const current = generation;
    try {
      const {study,pair} = selected;
      const name = byId('save-name').value.trim() || titleFor(pair);
      const entry = await snapshot(study,pair,name);
      if (generation !== current) return;
      if (project) await saveSummary(entry);
      else await transaction('browser',table => table.add({...entry,scope:'browser'}));
      if (generation !== current) return;
      status(project ? 'Saved in '+project.name+'.' : 'Saved on this device.');
      await refresh();
    } catch (error) {
      if (current === generation) status(error?.name === 'ConstraintError' ? 'This comparison is already saved.' :
        project && error.name === 'Error' ? error.message : 'Could not save. Use localhost or HTTPS and check storage.');
    } finally { button.disabled = false; }
  };
  root.onclick = async event => {
    const button = event.target.closest('[data-history]');
    if (!button) return;
    const item = records.find(r => r.id === button.dataset.id);
    const panel = byId('past');
    if (!item) return;
    const action = button.dataset.history;
    if (action === 'back') {
      list();
      root.querySelector('[data-id="'+item.id+'"]').focus();
      return;
    }
    if (action === 'copy') {
      if (!legacy || !maySave() || !confirm('Share this summary with project '+project.name+'? The browser copy stays on this device.')) return;
      button.disabled = true;
      try {
        await saveSummary(item);
        legacy = false;
        show('Copied to '+project.name+'.');
      } catch (error) { status(error.message); button.disabled = false; }
      return;
    }
    if (action === 'delete') {
      if (!confirm(shared() ? 'Delete this comparison for everyone in '+project.name+'?' :
        'Delete this saved comparison from this browser?')) return;
      try {
        if (shared()) await request('/'+item.id,{method:'DELETE'});
        else await transaction(item.scope,table => table.delete([item.scope,item.id]));
        status('Comparison deleted.');
        await refresh();
      } catch (error) { status(shared() ? error.message : 'Could not delete the comparison.'); }
      return;
    }
    byId('saved').hidden = byId('older').hidden = true;
    panel.hidden = false;
    const canDelete = !shared() || project.role === 'admin' ||
      (project.role === 'editor' && project.user === item.author);
    const describe = ({info}) => [...new Set([title(info),info.model,info.run].filter(Boolean))].join(' · ');
    panel.innerHTML = html`<div class="row heading">
      <button data-history="back" data-id="${item.id}">All comparisons</button>
      ${legacy ? html`<button data-history="copy" data-id="${item.id}">Copy to project</button>` : ''}
      ${canDelete ? html`<button data-history="delete" data-id="${item.id}">Delete</button>` : ''}</div>
      <div class="saved-info"><h2>${item.title}</h2><p class="muted">${new Date(item.saved).toLocaleString()} · ${item.paired} / ${item.total} paired</p>
      <p>Baseline · ${describe(item.base)}</p><p>Candidate · ${describe(item.candidate)}</p></div>
      ${tableView(item)}`;
    panel.querySelector('[data-history=back]').focus();
  };
  const titleFor = pair => (title(pair.candidate.info)+' · '+pair.candidate.info.run.slice(0,8)).slice(0,160);
  function show(message = '') {
    byId('save-history').hidden = !selected || legacy || !maySave();
    byId('legacy-history').hidden = !project || !maySave();
    byId('legacy-history').textContent = legacy ? 'Project history' : 'Previous browser saves';
    byId('history-location').textContent = legacy ? 'Choose a previous save to copy its summary to '+project.name+'.' :
      project ? 'Project history · '+project.name+'. Shared summaries exclude answers and individual votes.' :
      'Saved in this browser only. No answers or individual votes.';
    status(message);
    return refresh();
  }
  byId('legacy-history').onclick = () => { legacy = !legacy; show(); };
  return (study,pair,session) => {
    project = session;
    legacy = false;
    selected = pair ? {study,pair} : null;
    byId('save-name').value = pair ? titleFor(pair) : '';
    return show();
  };
}
