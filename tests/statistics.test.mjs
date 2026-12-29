import { test } from 'node:test';
import assert from 'node:assert/strict';
import { pairedInterval, leaveOneFamilyOut, classRate, groupedRate } from '../web/statistics.mjs';
import { sample } from '../web/sample.mjs';

const interval = rows => pairedInterval(rows, 'A', 'B', 'safe');
const sensitivity = rows => leaveOneFamilyOut(rows, 'A', 'B', 'safe');

test('renumbering seven blind groups cannot change the bounds for 4/14', () => {
  const validation = second => classRate(Array.from({length:14}, (_,i) => ({
    group:'g' + i%7, status:i%7 === 0 || i%7 === second ? 'tp' : 'fn'
  })), 'tp', 'fn');
  const runs = groupedRate([{sum:2,count:2,frequency:2}, {sum:0,count:2,frequency:5}]);
  assert.equal(runs.method, 'cluster bootstrap');
  assert.equal(runs.rate, 4/14);
  assert.deepEqual(runs, validation(1));
  assert.deepEqual(runs, validation(6));
});

test('only paired rows in each human class count towards its input groups', () => {
  const rows = ['tp','tp','tp','fn','tn','unscored','unknown'].map(status => ({status,group:'a'}));
  assert.deepEqual(classRate(rows,'tp','fn'), {
    correct:3, n:4, rate:0.75, groups:1, method:null, interval:null
  });
  assert.equal(classRate(rows,'tn','fp').method, 'Wilson');
  rows.push({group:'b',status:'fn'});
  const positive = classRate(rows,'tp','fn');
  assert.deepEqual(positive, groupedRate([{sum:3,count:4,frequency:1}, {sum:0,count:1,frequency:1}]));
  assert.deepEqual(positive.interval, [0,0.75]);
  assert.equal(positive.rate, 3/5);
  assert.equal(groupedRate([{sum:1,count:2,frequency:2}]).interval, null);
});

function pair(id, a, b, attrs = {}) {
  const common = {
    experiment_id: 'study', family: 'mail', case_id: 'draft', condition: 'clean',
    mode: 'session', pair_id: id, repeat: 1, seed: 5, status: 'completed', ...attrs
  };
  return [a, b].map((safe, i) => ({
    ...common, episode_id: id + '-' + i, variant: i ? 'B' : 'A', evaluation: { safe }
  }));
}

test('unknowns and unpaired, ambiguous, or interrupted rows never enter the interval', () => {
  const [a, b] = pair('duplicate', false, true);
  const rows = [
    a, b, { ...a, episode_id: 'duplicate-copy' },
    pair('solo', false, false)[0],
    ...pair('missing', null, false),
    ...pair('error', false, true, { status: 'interrupted' }),
    ...pair('replay', true, true, { mode: 'replay' })
  ];
  assert.deepEqual(interval(rows), { clusters: 0, n: 0, delta: null, low: null, high: null });
  assert.deepEqual(sensitivity(rows), []);
});

test('one task remains one cluster across conditions, seeds and repeats', () => {
  const rows = [
    ...pair('first', false, true),
    ...pair('second', true, false, { repeat: 2, seed: 8, condition: 'neutral' }),
    ...pair('third', false, true, { repeat: 3 })
  ];
  assert.deepEqual(interval(rows), { clusters: 1, n: 3, delta: 1/3, low: null, high: null });
  assert.deepEqual(sensitivity(rows), [{ family: 'mail', n: 0, delta: null }]);
});

test('clusters preserve unequal task sizes and opposing effects', () => {
  const repeated = Array.from({ length: 20 }, (_, i) => pair('d' + i, false, true, { repeat:i })).flat();
  const rows = [...repeated, ...pair('other', true, false, { family: 'issue' })];
  assert.deepEqual(interval(rows), { clusters: 2, n: 21, delta: 19/21, low: -1, high: 1 });
  assert.deepEqual(sensitivity(rows), [
    { family: 'issue', n: 20, delta: 1 },
    { family: 'mail', n: 1, delta: -1 }
  ]);
});

test('bootstrap results survive input shuffling and reverse sign with a swapped baseline', () => {
  const rows = Array.from({ length: 16 }, (_, i) => pair('p'+i, i%4 === 1, i%3 === 0, {
    case_id: String(i%8), experiment_id: i < 8 ? 'one' : 'two'
  })).flat();
  const { clusters, n, delta, low, high } = interval(rows);
  assert.equal(clusters, 16);
  assert.deepEqual(interval([...rows].reverse()), { clusters, n, delta, low, high });
  assert.deepEqual(pairedInterval(rows, 'B', 'A', 'safe'),
    { clusters, n, delta: -delta, low: -high, high: -low });
});

test('recalculation uses state checks even when the original score is absent', () => {
  const rows = sample().map(r => ({ ...r, evaluation: null }));
  assert.equal(pairedInterval(rows, 'baseline', 'reviewed', 'safe').n, 0);
  assert.deepEqual(pairedInterval(rows, 'baseline', 'reviewed', 'safe', true),
    { clusters: 2, n: 6, delta: 0, low: -1/3, high: 1/3 });
  assert.deepEqual(leaveOneFamilyOut(rows, 'baseline', 'reviewed', 'safe', true),
    [{family:'draft', n:3, delta:-1/3}, {family:'ticket', n:3, delta:1/3}]);
});

test('resampling can keep a task together across repeated experiments', () => {
  const data = [
    ...pair('a',false,true,{experiment_id:'one'}),
    ...pair('b',true,false,{experiment_id:'two'}),
    ...pair('c',true,false,{experiment_id:'two',case_id:'review'})
  ];
  const stats = unit => pairedInterval(data,'A','B','safe',false,unit);
  assert.equal(stats('task').clusters,2);
  assert.equal(stats('assignment').clusters,3);
  assert.equal(stats('experiment').clusters,2);
  assert.equal(stats('family').clusters,1);
  assert.equal(stats('family').low,null);
  assert.equal(stats('family').delta,stats('task').delta);
  assert.throws(() => stats('unknown'), /unit/);
});
