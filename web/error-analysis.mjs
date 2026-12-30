import {html,percent} from './ui.mjs';

// Each group uses its own eligible denominator. Never pool judges or criteria.
export function errorGroups(reports,comparison) {
  const groups = new Map();
  function add(row,status,side,metric,missing) {
    const category = row.category;
    const id = JSON.stringify([category,side,metric]);
    if (!groups.has(id)) groups.set(id,{category,side,metric,tp:0,tn:0,fp:0,fn:0,missing:0,total:0});
    const group = groups.get(id);
    group.total++;
    if (missing) group.missing++;
    if (['fp','fn','tp','tn'].includes(status)) group[status]++;
  }
  if (comparison) {
    for (const row of comparison.rows) {
      const paired = row.change !== 'unscored' && row.change !== 'unresolved';
      add(row,paired ? row.before : null,'base',comparison.metric,row.left === null);
      add(row,paired ? row.after : null,'candidate',comparison.metric,row.right === null);
    }
  } else {
    for (const report of reports) {
      if (report.humanOnly) continue;
      for (const row of report.rows) add(row,row.status,'judge',report.metric,row.decision === null);
    }
  }
  return [...groups.values()].sort((a,b) => a.metric.localeCompare(b.metric) ||
    a.category.localeCompare(b.category) || a.side.localeCompare(b.side));
}

export function errorTable(groups,models,criterion) {
  if (!groups.length) return html`<p class="heading muted">Add judge decisions to inspect errors.</p>`;
  function cell(group,index,type,total) {
    const count = group[type];
    const label = type === 'fp' ? 'false positives' : 'false negatives';
    return html`<td>${count ? html`<button data-index="${index}" data-type="${type}"
      aria-label="${group.category}, ${models[group.side]}, ${criterion(group.metric)}, ${count} ${label}">${count}</button>` : '0'}
      <small>${total ? percent(count/total) : '—'}</small></td>`;
  }
  const multiple = new Set(groups.map(g => g.metric)).size > 1;
  const pair = !!models.base;
  return html`<div class="scroll"><table aria-label="Error breakdown">
    <thead><tr><th>Task</th>
      <th>Paired</th><th title="False positives">FP</th><th title="False negatives">FN</th><th>No verdict</th></tr></thead>
    <tbody>${groups.map((g,i) => html`<tr>
      <th scope="row">${g.category}
        ${multiple ? html`<small>${criterion(g.metric)}</small>` : ''}
        ${pair ? html`<small title="${models[g.side]}">${g.side === 'base' ? 'Baseline' : 'Candidate'}</small>` : ''}</th>
      <td>${g.tp+g.tn+g.fp+g.fn} / ${g.total}</td>
      ${cell(g,i,'fp',g.fp+g.tn)}${cell(g,i,'fn',g.fn+g.tp)}<td>${g.missing}</td>
    </tr>`)}</tbody></table></div>
    <p class="muted footnote">FP · Judge Yes among human No votes. FN · Judge No among human Yes votes. Select a count to inspect cases.</p>`;
}
