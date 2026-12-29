import test from 'node:test';
import assert from 'node:assert/strict';
import { difference, html, message, outcome, matchesFilter, parseRows, percent } from '../web/ui.mjs';

test('fields in nested templates are rendered as text', () => {
  const values = ['<strong>', 'A&B', '" onfocus="test'];
  assert.equal(String(html`<div>${values.map(v => html`<b>${v}</b>`)}</div>`),
    '<div><b>&lt;strong&gt;</b><b>A&amp;B</b><b>&quot; onfocus=&quot;test</b></div>');
});

test('the public comparison matches cases by identity and keeps runtime errors distinct', () => {
  const result = (id, passed) => ({ case: { id }, passed });
  const a = { results: [result('a', true), result('b', false), result('c', false)] };
  const b = { results: [result('c', false), result('b', true), result('a', false)] };
  const diff = difference(b, a);
  assert.deepEqual(diff, { improvements: ['b'], regressions: ['a'] });
  assert.equal(outcome(b.results[1], diff), 'Improved');
  assert.equal(outcome(b.results[2], diff), 'Regression');
  assert.equal(outcome({ ...b.results[2], error: 'Timeout' }, diff), 'Model error');
  assert.equal(outcome(b.results[0], diff), 'Failed');
});

test('a runtime error remains a regression and cannot be labelled', () => {
  const row = { case: { id: 'timeout' }, error: 'Timed out', passed: false };
  const diff = { regressions: ['timeout'], improvements: [] };
  assert.ok(matchesFilter(row, 'Model error'));
  assert.ok(matchesFilter(row, 'Failed'));
  assert.ok(matchesFilter(row, 'Regression', diff));
  assert.equal(matchesFilter(row, 'Unlabelled'), false);
  assert.equal(matchesFilter(row, 'Improved', diff), false);
});

test('an unavailable judge does not hide an answer or its deterministic improvement', () => {
  const row = { case: { id: 'exact' }, judge_error: 'Timeout', passed: true };
  const diff = { improvements: ['exact'], regressions: [] };
  assert.equal(outcome(row, diff), 'Judge error');
  assert.ok(matchesFilter(row, 'Judge error'));
  assert.ok(matchesFilter(row, 'Unlabelled'));
  assert.ok(matchesFilter(row, 'Improved', diff));
  assert.equal(matchesFilter(row, 'Failed'), false);
  assert.equal(matchesFilter(row, 'Model error'), false);
  assert.equal(matchesFilter({ ...row, human_ok: false }, 'Unlabelled'), false);
});

test('zero rates are distinct from an absent score', () => {
  assert.equal(percent(0), '0%');
  assert.equal(percent(null), '—');
  assert.equal(percent(2 / 3), '66.67%');
});

test('invalid input and API validation errors identify the affected field', () => {
  assert.throws(() => parseRows('{}'), /array/);
  assert.throws(() => parseRows('[]'), /array/);
  assert.throws(() => parseRows('no'), /JSON/);
  assert.deepEqual(parseRows('[{"id": "a"}]'), [{ id: 'a' }]);
  assert.equal(message([{ loc: ['body', 'cases', 1, 'id'], msg: 'Missing' }]), 'cases.1.id · Missing');
});
