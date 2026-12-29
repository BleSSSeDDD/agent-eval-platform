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

export function evidence(json) {
  if (json.startsWith('"')) {
    const text = JSON.parse(json);
    // Match the offline ballot. Keep quotes around strings that look like JSON.
    if (text.trim()) {
      try { JSON.parse(text); }
      catch { return html`<p class="evidence-text" dir="auto">${text}</p>`; }
    }
  }
  return html`<pre>${json}</pre>`;
}

// 95% Wilson score interval for one class of independently labelled answers.
export function rateInterval(hits, n) {
  if (!n) return null;
  const z = 1.959963984540054;
  const mid = hits + z*z/2;
  const half = z * Math.sqrt(hits * (1 - hits/n) + z*z/4);
  return [hits ? (mid-half)/(n+z*z) : 0, hits === n ? 1 : (mid+half)/(n+z*z)];
}

export function rateFromPercent(input) {
  // Shift the decimal point before the first binary floating-point conversion.
  const [mantissa, power = '0'] = input.toLowerCase().split('e');
  const rate = Number(mantissa + 'e' + (Number(power) - 2));
  if (!Number.isFinite(rate) || rate < 0 || rate > 1) throw Error('Expected 0 to 100 percent.');
  return rate;
}

export function encodeRows(metadata, field, text) {
  parseRows(text);
  // Validated raw arrays preserve large integer IDs and distinguish 1.0 from 1.
  return '{' + [JSON.stringify(field) + ':' + text, JSON.stringify(metadata).slice(1, -1)]
    .filter(Boolean).join(',') + '}';
}

export function readResponse(text) {
  if (!JSON.rawJSON) return JSON.parse(text);
  return JSON.parse(text, (key, value, context) => {
    if (typeof value !== 'number' || !context?.source || String(value) === context.source) return value;
    // Keep arithmetic available for statistics while displaying the server's original JSON.
    const number = new Number(value);
    number.toJSON = () => JSON.rawJSON(context.source);
    return number;
  });
}

export function difference(report, baseline) {
  const prior = new Map(baseline.results.map(r => [r.case.id, r]));
  const regressions = [], improvements = [], excluded = [];
  const unknown = r => r.error || (r.case.match === 'judge' && r.judge_ok == null);
  for (const result of report.results) {
    const previous = prior.get(result.case.id);
    if (!previous || unknown(result) || unknown(previous)) excluded.push(result.case.id);
    else if (previous.passed !== result.passed) {
      (result.passed ? improvements : regressions).push(result.case.id);
    }
  }
  return { regressions, improvements, ...(excluded.length ? {excluded} : {}) };
}

export function gateReason(report) {
  if (report.gate_passed) return 'Pass';
  const reasons = [];
  if (report.pass_rate < report.min_pass) reasons.push('below threshold');
  const count = report.counts?.regressions ?? report.regressions.length;
  if (count) reasons.push(count + (count === 1 ? ' regression' : ' regressions'));
  if (report.errors) reasons.push(report.errors + (report.errors === 1 ? ' error' : ' errors'));
  return ['Fail', ...reasons].join(' · ');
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
    case 'False pass': return row.human_ok === false && row.judge_ok === true;
    case 'False fail': return row.human_ok === true && row.judge_ok === false;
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

// Hashes identify runs and Studio views. Moving focus must preserve the route.
if (typeof document !== 'undefined') {
  document.querySelector('.skip')?.addEventListener('click', () => {
    const target = document.querySelector('main');
    if (!target || target.inert) return;
    target.focus({preventScroll:true});
    target.scrollIntoView({block:'start'});
  });
}
