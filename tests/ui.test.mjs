import test from 'node:test';
import assert from 'node:assert/strict';
import {
  difference, encodeRows, gateReason, html, message, outcome, matchesFilter,
  parseRows, percent, rateFromPercent, readResponse, rateInterval, evidence
} from '../web/ui.mjs';

test('judge agreement keeps missing verdicts and empty classes separate', () => {
  assert.equal(rateInterval(0,0),null);
  assert.equal(rateInterval(0,1)[0],0);
  assert.equal(rateInterval(1,1)[1],1);
  assert.ok(Math.abs(rateInterval(1,1)[0] - 0.2065493) < 1e-6);
  assert.ok(matchesFilter({human_ok:false,judge_ok:true},'False pass'));
  assert.ok(matchesFilter({human_ok:true,judge_ok:false},'False fail'));
  assert.ok(!matchesFilter({human_ok:true,judge_ok:null},'False fail'));
  assert.ok(!matchesFilter({human_ok:null,judge_ok:true},'False pass'));
});

test('human evidence displays quoted text without treating it as markup', () => {
  assert.match(String(evidence(JSON.stringify('<script>'))), /&lt;script&gt;/);
  assert.match(String(evidence('9007199254740993')), /9007199254740993/);
});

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

test('a runtime error cannot be labelled and is excluded from paired changes', () => {
  const row = { case: { id: 'timeout' }, error: 'Timed out', passed: false };
  const diff = difference({results:[row]}, {results:[{case:row.case, passed:true}]});
  assert.ok(matchesFilter(row, 'Model error'));
  assert.ok(matchesFilter(row, 'Failed'));
  assert.deepEqual(diff.excluded, ['timeout']);
  assert.equal(matchesFilter(row, 'Regression', diff), false);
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

test('threshold conversion shifts decimals before floating-point conversion', () => {
  assert.equal(rateFromPercent('98.4'), 123 / 125);
  assert.equal(rateFromPercent('9.84e1'), 123 / 125);
  assert.equal(rateFromPercent('0'), 0);
  assert.equal(rateFromPercent('100'), 1);
  assert.throws(() => rateFromPercent('101'), /percent/);
  assert.equal(gateReason({pass_rate:0.98, min_pass:0.95, regressions:['case-a'], errors:0}),
    'Fail · 1 regression');
});

test('keep numeric inputs intact in run requests, dataset uploads and displayed evidence', () => {
  const raw = '[{"id":"a","input":9007199254740993,"expected":1.0}]';
  const body = encodeRows({name:'"test"'}, 'cases', raw);
  assert.ok(body.includes(raw));
  assert.equal(JSON.parse(body).name, '"test"');
  if (JSON.rawJSON) assert.equal(JSON.stringify(readResponse(raw)), raw);
  assert.throws(() => encodeRows({}, 'predictions', '[],"name":"x"'), /JSON/);
});

test('judge outage is not a regression when a verdict is required', () => {
  const item = {case:{id:'a',match:'judge'}, judge_ok:true, passed:true};
  const timedOut = {...item, judge_ok:null, judge_error:'offline', passed:false};
  const diff = difference({results:[timedOut]}, {results:[item]});
  assert.deepEqual(diff,{improvements:[],regressions:[],excluded:['a']});
});

test('invalid input and API validation errors identify the affected field', () => {
  assert.throws(() => parseRows('{}'), /array/);
  assert.throws(() => parseRows('[]'), /array/);
  assert.throws(() => parseRows('no'), /JSON/);
  assert.deepEqual(parseRows('[{"id": "a"}]'), [{ id: 'a' }]);
  assert.equal(message([{ loc: ['body', 'cases', 1, 'id'], msg: 'Missing' }]), 'cases.1.id · Missing');
});
