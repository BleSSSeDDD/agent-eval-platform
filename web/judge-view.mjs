import {html,percent} from './ui.mjs';

const difference = (a,b,unit = '') => {
  if (a == null || b == null) return '—';
  const n = Number(((b-a) * (unit ? 100 : 1)).toFixed(2));
  return (n > 0 ? '+' : '') + n + unit;
};

export function comparisonTable(result) {
  const {base:a,candidate:b,counts:c} = result;
  const rate = value => html`<td><strong>${percent(value.rate)}</strong>
    <small>${value.correct} / ${value.n}</small></td>`;
  const rateRow = (title,key) => html`<tr><th scope="row">${title}</th>
    ${rate(a[key])}${rate(b[key])}<td>${difference(a[key].rate,b[key].rate,' pp')}</td></tr>`;
  const countRow = (title,key) => html`<tr><th scope="row">${title}</th>
    <td>${a[key]}</td><td>${b[key]}</td><td>${difference(a[key],b[key])}</td></tr>`;
  return html`<div class="scroll"><table class="comparison" aria-label="Judge versions on shared labels">
    <thead><tr><th>Metric</th><th>Baseline</th><th>Candidate</th><th>Change</th></tr></thead>
    <tbody>${rateRow('TPR','tpr')}${rateRow('TNR','tnr')}
      ${countRow('False positives','fp')}${countRow('False negatives','fn')}</tbody>
  </table></div>
  <div class="summary">
    <div class="tools">
      <button class="btn" data-result="fixed">Fixed · ${c.fixed}</button>
      <button class="btn" data-result="regressed">Regressed · ${c.regressed}</button>
      ${c.unresolved ? html`<button class="btn" data-result="unresolved">Unresolved · ${c.unresolved}</button>` : ''}
      ${a.missing || b.missing ? html`<button class="btn" data-result="unscored">No verdict · ${result.rows.filter(r => r.left === null || r.right === null).length}</button>` : ''}
    </div>
    <p>Only definite labels scored by both versions count. Rate changes are in percentage points.</p>
    ${a.missing || b.missing ? html`<p>Missing verdicts on all cases · Baseline ${a.missing} · Candidate ${b.missing}</p>` : ''}
    ${!a.tpr.n || !a.tnr.n ? html`<p class="caution">Both human classes are needed to measure acceptance and rejection.</p>` : ''}
    ${result.sample === 'selected' ? html`<p class="caution">Selected cases are for error analysis only.</p>` : ''}
  </div>`;
}

export function comparedRows(rows,caseNames,changes,labels) {
  function decision(value,status) {
    return html`<td class="${status}">${value == null ? '—' : value ? 'Yes' : 'No'}
      ${['fp','fn'].includes(status) ? html`<small>${labels[status]}</small>` : ''}</td>`;
  }
  return html`<div class="scroll"><table aria-label="Case changes">
    <thead><tr><th>Card</th><th>Human</th><th>Baseline</th><th>Candidate</th><th>Result</th></tr></thead>
    <tbody>${rows.map(row => html`<tr>
      <td class="mono">${row.key}${caseNames.has(row.key) ? html`<small>${caseNames.get(row.key)}</small>` : ''}</td>
      <td>${labels[row.human] ?? (row.human === 'yes' ? 'Yes' : 'No')}</td>
      ${decision(row.left,row.before)}${decision(row.right,row.after)}
      <td class="${row.change}">${changes[row.change]}</td>
    </tr>`)}</tbody>
  </table></div>`;
}
