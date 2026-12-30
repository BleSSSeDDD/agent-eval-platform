import {html,percent} from './ui.mjs';

const difference = (a,b,unit = '') => {
  if (a == null || b == null) return '—';
  const n = Number(((b-a) * (unit ? 100 : 1)).toFixed(2));
  return (n > 0 ? '+' : '') + n + unit;
};

export function comparisonTable(result) {
  const {base:a,candidate:b,counts:c,deltas} = result;
  const rate = value => html`<td><strong>${percent(value.rate)}</strong>
    <small>${value.correct ?? value.scored} / ${value.n ?? value.total}</small></td>`;
  const points = value => difference(0,value,' pp');
  const bound = value => difference(0,value*100);
  const rateRow = (title,key) => {
    const {interval,delta,reason} = deltas[key];
    return html`<tr><th scope="row">${title}</th>
      ${rate(a[key])}${rate(b[key])}<td>${points(delta)}
        <small>${interval ? '95% CI ' + interval.map(bound).join(' to ') : 'No CI · ' + reason}</small>
      </td></tr>`;
  };
  const small = Object.entries(deltas).filter(([,d]) => d.smallSample)
    .map(([key,d]) => key.toUpperCase() + ' (' + d.groups + (d.groups === 1 ? ' group)' : ' groups)'));
  const uncertain = Object.values(deltas).some(({interval:i}) => i && i[0] <= 0 && i[1] >= 0);
  const countRow = (title,key) => html`<tr><th scope="row">${title}</th>
    <td>${a[key]}</td><td>${b[key]}</td><td>${difference(a[key],b[key])}</td></tr>`;
  return html`<div class="scroll"><table class="comparison" aria-label="Judge versions on shared labels">
    <thead><tr><th>Metric</th><th>Baseline</th><th>Candidate</th><th>Change</th></tr></thead>
    <tbody><tr><th scope="row">Coverage</th>${rate(a.coverage)}${rate(b.coverage)}
      <td>${difference(a.coverage.rate,b.coverage.rate,' pp')}</td></tr>
      ${rateRow('TPR','tpr')}${rateRow('TNR','tnr')}
      ${countRow('False positives','fp')}${countRow('False negatives','fn')}</tbody>
  </table></div>
  <div class="summary">
    ${result.rows ? html`<div class="tools">
      <button class="btn" data-result="fixed">Fixed · ${c.fixed}</button>
      <button class="btn" data-result="regressed">Regressed · ${c.regressed}</button>
      ${c.unresolved ? html`<button class="btn" data-result="unresolved">Unresolved · ${c.unresolved}</button>` : ''}
      ${a.missing || b.missing ? html`<button class="btn" data-result="unscored">No verdict · ${result.rows.filter(r => r.left === null || r.right === null).length}</button>` : ''}
    </div>` : html`<p>Fixed · ${c.fixed} &nbsp; Regressed · ${c.regressed} &nbsp; Unresolved · ${c.unresolved}</p>`}
    ${result.coverageDropped ? html`<p class="caution"><strong>Coverage dropped.</strong> The candidate skipped more labelled cases. Paired rates may hide errors.</p>` : ''}
    ${a.missing || b.missing ? html`<p>Missing verdicts on all cases · Baseline ${a.missing} · Candidate ${b.missing}</p>` : ''}
    ${small.length ? html`<p class="caution">Small sample · ${small.join(', ')}. Treat changes as exploratory.</p>` : ''}
    ${uncertain ? html`<p>A 95% interval that includes zero leaves the direction of change uncertain.</p>` : ''}
    ${!a.tpr.n || !a.tnr.n ? html`<p class="caution">Both human classes are needed to measure acceptance and rejection.</p>` : ''}
    ${result.sample === 'selected' ? html`<p class="caution">Selected cases are for error analysis only.</p>` : ''}
  </div>`;
}

export function arbitration(row) {
  if (!row.third) return '';
  const value = {missing:'Pending',unknown:'Unsure',yes:'Yes',no:'No'}[row.third];
  return html`<small>Tiebreaker · ${value}</small>`;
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
      <td>${labels[row.human] ?? (row.human === 'yes' ? 'Yes' : 'No')}${arbitration(row)}</td>
      ${decision(row.left,row.before)}${decision(row.right,row.after)}
      <td class="${row.change}">${changes[row.change]}</td>
    </tr>`)}</tbody>
  </table></div>`;
}
