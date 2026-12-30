import {html,percent} from './ui.mjs';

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
          <small>${new Date(item.saved).toLocaleString(undefined,{dateStyle:'short',timeStyle:'short'})}</small></td>
        ${rate(item,'tpr')}${rate(item,'tnr')}
        <td>${percent(item.candidate.coverage.rate)}<small>${item.candidate.coverage.scored} / ${item.candidate.coverage.total}</small></td>
      </tr>`)}</tbody></table></div></section>`;
}

export function historyView(root,criterion,tableView) {
  let scope = 'private-browser', selected, records = [], generation = 0;
  const byId = id => root.querySelector('#'+id);
  const status = text => { byId('history-message').textContent = text; };
  async function refresh() {
    const request = ++generation;
    byId('saved').replaceChildren();
    byId('past').hidden = true;
    try {
      const items = await transaction(scope);
      if (request !== generation) return;
      records = items.sort((a,b) => b.saved-a.saved);
      const series = new Map();
      for (const item of records) {
        if (!series.has(item.cohort)) series.set(item.cohort,[]);
        series.get(item.cohort).push(item);
      }
      byId('saved').innerHTML = records.length ? html`<p class="footnote muted">Candidate rates and changes from baseline, grouped by the same labels and paired cases.</p>
        ${[...series.values()].map(items => trajectory(items,criterion))}` :
        html`<p class="footnote muted">No comparisons saved. Choose Compare versions, then save a comparison here.</p>`;
    } catch { status('Browser storage is unavailable. Use Export JSON instead.'); }
  }
  byId('save-history').onsubmit = async event => {
    event.preventDefault();
    const button = byId('store');
    if (!selected || button.disabled) return;
    button.disabled = true;
    try {
      const {study,pair} = selected;
      const title = byId('save-name').value.trim() || titleFor(pair);
      const key = scope;
      const entry = await snapshot(study,pair,title);
      await transaction(key,table => table.add({...entry,scope:key}));
      status('Saved on this device.');
      await refresh();
    } catch (error) {
      status(error?.name === 'ConstraintError' ? 'This comparison is already saved.' :
        'Could not save. Check browser storage and use localhost or HTTPS.');
    } finally { button.disabled = false; }
  };
  root.onclick = async event => {
    const button = event.target.closest('[data-history]');
    if (!button) return;
    const item = records.find(r => r.id === button.dataset.id);
    const panel = byId('past');
    if (!item) return;
    if (button.dataset.history === 'back') {
      panel.hidden = true;
      byId('saved').hidden = false;
      root.querySelector('[data-id="'+item.id+'"]').focus();
      return;
    }
    if (button.dataset.history === 'delete') {
      if (!confirm('Delete this saved comparison from this browser?')) return;
      try {
        await transaction(scope,table => table.delete([scope,item.id]));
        byId('saved').hidden = false;
        status('Comparison deleted.');
        await refresh();
      } catch { status('Could not delete the comparison.'); }
      return;
    }
    byId('saved').hidden = true;
    panel.hidden = false;
    const describe = ({info}) => [...new Set([title(info),info.model,info.run].filter(Boolean))].join(' · ');
    panel.innerHTML = html`<div class="row heading">
      <button data-history="back" data-id="${item.id}">All comparisons</button>
      <button data-history="delete" data-id="${item.id}">Delete</button></div>
      <div class="saved-info"><h2>${item.title}</h2><p class="muted">${new Date(item.saved).toLocaleString()} · ${item.paired} / ${item.total} paired</p>
      <p>Baseline · ${describe(item.base)}</p><p>Candidate · ${describe(item.candidate)}</p></div>
      ${tableView(item)}`;
    panel.querySelector('[data-history=back]').focus();
  };
  const titleFor = pair => title(pair.candidate.info)+' · '+pair.candidate.info.run.slice(0,8);
  return (study,pair,namespace) => {
    scope = namespace;
    selected = pair ? {study,pair} : null;
    byId('save-history').hidden = !pair;
    byId('save-name').value = pair ? titleFor(pair) : '';
    byId('saved').hidden = false;
    status('');
    return refresh();
  };
}
