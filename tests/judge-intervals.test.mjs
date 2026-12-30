import {test} from 'node:test';
import assert from 'node:assert/strict';
import {pairedRateDelta} from '../web/judge-intervals.mjs';

const group = (group,change,n = 1,human = 'yes') => Array.from({length:n}, () => ({group,change,human}));
const tpr = rows => pairedRateDelta(rows,'yes');

test('paired changes retain per-answer weights and resample only groups in that class', () => {
  const rows = [...group('x','fixed',20),...group('y','regressed'),
    ...group('x','regressed',2,'no'),...group('z','unchanged',2,'no')];
  assert.deepEqual(tpr(rows),{
    n:21, groups:2, delta:19/21, interval:[-1,1], method:'paired cluster bootstrap',
    reason:null, smallSample:true
  });
  const tnr = pairedRateDelta(rows,'no');
  assert.equal(tnr.groups,2);
  assert.equal(tnr.n,4);
  assert.equal(tnr.delta,-.5);
  assert.deepEqual(tnr.interval,[-1,0]);
});

test('one input and constant group changes cannot establish an interval', () => {
  const repeat = [...group('x','fixed',90), ...group('x','regressed',10)];
  const one = tpr(repeat);
  assert.equal(one.interval,null);
  assert.equal(one.reason,'one group');
  assert.equal(one.smallSample,true);
  const constant = tpr([...repeat,...group('y','fixed',9),...group('y','regressed')]);
  assert.equal(constant.delta,.8);
  assert.equal(constant.interval,null);
  assert.equal(constant.reason,'no spread');
  assert.equal(constant.method,null);
  assert.equal(tpr([...group('x','unchanged'),...group('y','unchanged')]).interval,null);
});

test('intervals survive blind shuffling and reverse sign even at a tie with unequal groups', () => {
  const fixed = Array.from({length:13},(_,i) => group('f'+i,'fixed')).flat();
  const stable = Array.from({length:24},(_,i) => group('s'+i,'unchanged',1+i%3)).flat();
  for (const negative of [2,13]) {
    const rows = [...fixed,...stable,...group('r','regressed',negative)];
    const result = tpr(rows);
    const [low,high] = result.interval;
    assert.equal(result.smallSample,false);
    assert.equal(result.groups,38);
    assert.equal(result.delta,(13-negative)/rows.length);
    assert.ok(low < high && low >= -1 && high <= 1);
    assert.deepEqual(tpr(rows.toReversed().map(r => ({...r,group:'rename'+r.group}))),result);
    const opposite = {unchanged:'unchanged',fixed:'regressed',regressed:'fixed'};
    const reversed = tpr(rows.map(r => ({...r,change:opposite[r.change]})));
    assert.equal(reversed.delta,-result.delta || 0);
    assert.deepEqual(reversed.interval,[-high || 0,-low || 0]);
  }
});
