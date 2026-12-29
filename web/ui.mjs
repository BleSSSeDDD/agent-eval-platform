// Dynamic values are always text unless they came from another template.
class Fragment {
  constructor(html) { this.html = html; }
  toString() { return this.html; }
}

const escape = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
function render(value) {
  if (value instanceof Fragment) return value.html;
  if (Array.isArray(value)) return value.map(render).join('');
  return String(value ?? '').replace(/[&<>"']/g, char => escape[char]);
}

export function html(parts, ...values) {
  return new Fragment(parts.reduce((out, part, index) => out + render(values[index - 1]) + part, ''));
}

export function percent(n) {
  return n == null ? '—' : `${+(100 * n).toFixed(2)}%`;
}

export function difference(report, baseline) {
  const prior = new Map(baseline.results.map(r => [r.case.id, r.passed]));
  const regressions = [], improvements = [];
  for (const result of report.results) {
    if (prior.get(result.case.id) !== result.passed) {
      (result.passed ? improvements : regressions).push(result.case.id);
    }
  }
  return { regressions, improvements };
}

export function outcome(row, comparison) {
  if (row.error) return 'Model error';
  if (row.judge_error) return 'Judge error';
  if (comparison?.regressions.includes(row.case.id)) return 'Regression';
  if (comparison?.improvements.includes(row.case.id)) return 'Improved';
  return row.passed ? 'Passed' : 'Failed';
}

export function matchesFilter(row, filter, comparison) {
  switch (filter) {
    case 'All': return true;
    case 'Failed': return !row.passed;
    case 'Model error': return !!row.error;
    case 'Judge error': return !!row.judge_error;
    case 'Unlabelled': return !row.error && row.human_ok == null;
    case 'Regression': return comparison?.regressions.includes(row.case.id) ?? false;
    case 'Improved': return comparison?.improvements.includes(row.case.id) ?? false;
    default: return false;
  }
}

export function parseRows(text) {
  let records;
  try {
    records = JSON.parse(text);
  } catch {
    throw Error('Enter valid JSON or choose a JSON file.');
  }
  if (!Array.isArray(records) || !records.length) throw Error('Expected a non-empty JSON array.');
  return records;
}

export function message(detail) {
  if (!Array.isArray(detail)) return typeof detail === 'string' ? detail : 'Request failed.';
  return detail.slice(0, 3).map(item =>
    [item.loc.slice(1).join('.'), item.msg].filter(Boolean).join(' · ')
  ).join('\n');
}
