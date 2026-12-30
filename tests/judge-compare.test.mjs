import {test} from 'node:test';
import assert from 'node:assert/strict';
import {assess,readKey} from '../web/judgments.mjs';
import {compareJudges,linkJudge} from '../web/judge-compare.mjs';
import {comparisonTable} from '../web/judge-view.mjs';

function kit(run,decisions) {
  return {
    schema:'agent-eval-validation/1',version:'form-'+run,source:'model',
    run,excluded:0,assignment:'fixed',judgeInfo:{run,model:'model',evaluatorId:'rules-'+run,
      evaluatorName:'Facts',evaluatorVersion:Number(run)},
    items:decisions.map((decision,i)=>({
      key:'B'+i,case:'private-case-'+i,group:'g'+i,sample:'run',track:'answers',
      checks:[{metric:'answer',field:'answer',decision}]
    }))
  };
}
const votes = (reviewer,labels) => ({
  version:'form-1',reviewer,answers:Object.fromEntries(labels.map((answer,i) => ['B'+i,{answer}]))
});
const first = kit('1',[true,false,true,false,null,true,false]);
const second = kit('2',[true,true,false,true,false,null,false]);
const a = votes('a',['yes','yes','no','no','no','no','no']);
const b = votes('b',['yes','yes','no','no','no','no','yes']);

test('compare only shared labels by case identity across random ballot codes', () => {
  const shuffled = structuredClone(second);
  shuffled.items.reverse();
  shuffled.items.forEach((card,i) => Object.assign(card,{key:'B'+i,group:'new'+i}));
  const labels = assess(first,a,b);
  const old = linkJudge(first,first), next = linkJudge(first,shuffled);
  const result = compareJudges(labels.reports[0],old,next);
  assert.equal(result.paired,4);
  assert.deepEqual(result.counts,{fixed:2,regressed:1,unscored:2,unchanged:1,unresolved:1});
  assert.equal(result.base.tpr.rate,.5);
  assert.equal(result.candidate.tpr.rate,1);
  assert.equal(result.candidate.fp,1);
  assert.equal(result.candidate.fn,0);
  assert.equal(result.base.missing,1);
  assert.equal(result.candidate.missing,1);
  assert.deepEqual(result.base.coverage,{scored:5,total:6,rate:5/6});
  assert.deepEqual(result.candidate.coverage,result.base.coverage);
  assert.equal(result.coverageDropped,false);
  assert.equal(result.deltas.tpr.delta,.5);
  assert.deepEqual(result.deltas.tpr.interval,[0,1]);
  assert.equal(result.deltas.tnr.delta,0);
  assert.deepEqual(result.deltas.tnr.interval,[-1,1]);
  const view = String(comparisonTable(result));
  assert.match(view,/95% CI 0 to \+100/);
  assert.match(view,/includes zero/);
  assert.doesNotMatch(view,/Coverage dropped/);
  assert.equal(result.candidate.info.evaluatorVersion,2);
  assert.equal(result.rows[1].key,'B1');
  assert.equal(result.rows[1].before,'fn');
  assert.equal(result.rows[1].after,'tp');
  assert.equal(result.rows[5].change,'unscored');
  assert.ok(!JSON.stringify({labels,result}).includes('private-case-'));
  assert.equal(compareJudges(labels.reports[0],next,old).counts.regressed,2);
  assert.throws(() => compareJudges(labels.reports[0],old,old),/different judge runs/);
});

test('a candidate can miss more definite labels despite fewer missing verdicts overall', () => {
  const key = kit('1',[true,false,true,false,null,null,null]);
  const more = kit('2',[true,null,false,null,false,false,false]);
  key.items[0].category = more.items[0].category = 'math';
  const {reports:[r]} = assess(key,
    votes('a',['yes','yes','no','no','unknown','yes','yes']),
    votes('b',['yes','yes','no','no','yes','','no']));
  const base = linkJudge(key,key), next = linkJudge(key,more);
  const result = compareJudges(r,base,next);
  assert.equal(result.rows[0].category,'math');
  assert.deepEqual(result.base.coverage,{scored:4,total:4,rate:1});
  assert.deepEqual(result.candidate.coverage,{scored:2,total:4,rate:.5});
  assert.equal(result.base.missing,3);
  assert.equal(result.candidate.missing,2);
  assert.equal(result.coverageDropped,true);
  assert.equal(result.paired,2);
  assert.equal(result.deltas.tpr.n,1);
  assert.equal(result.deltas.tpr.delta,0);
  assert.equal(result.deltas.tnr.delta,1);
  assert.equal(result.deltas.tnr.interval,null);
  assert.equal(result.counts.fixed,1);
  const view = String(comparisonTable(result));
  assert.match(view,/Coverage dropped/);
  assert.match(view,/Small sample/);
  assert.match(view,/No CI · one group/);
  assert.match(view,/No verdict · 5/);
  assert.match(view,/Baseline 3 · Candidate 2/);
  const swapped = compareJudges(r,next,base);
  assert.equal(swapped.coverageDropped,false);
  assert.equal(swapped.deltas.tnr.delta,-1);
});

test('no definite labels is different from zero judge coverage', () => {
  const key = kit('1',[null,null]), other = kit('2',[true,false]);
  const base = linkJudge(key,key), next = linkJudge(key,other);
  for (const known of [true,false]) {
    const {reports:[r]} = assess(key,votes('a',[known ? 'yes' : 'unknown','']));
    const result = compareJudges(r,base,next);
    assert.deepEqual(result.base.coverage,{scored:0,total:known ? 1 : 0,rate:known ? 0 : null});
    assert.equal(result.candidate.coverage.rate,known ? 1 : null);
    assert.equal(result.deltas.tpr.delta,null);
    assert.equal(result.deltas.tnr.delta,null);
    assert.equal(result.deltas.tpr.reason,'no pairs');
    assert.equal(result.coverageDropped,false);
    assert.doesNotMatch(String(comparisonTable(result)),/undefined|NaN|Infinity|95% CI/);
  }
});

test('rejects mismatched evidence, phase, case mapping, groups, criteria and incomplete metadata', () => {
  for (const mutate of [
    k => { k.assignment = 'other'; }, k => { k.phase = 'dev'; },
    k => { k.items[0].case = k.items[1].case; }, k => { k.items[0].group = k.items[1].group; },
    k => { k.items[0].track = 'other'; }, k => { k.items[0].checks[0].metric = 'useful'; },
    k => { k.excluded++; }, k => { delete k.assignment; }, k => { delete k.judgeInfo; },
    k => { k.judgeInfo.evaluatorVersion = null; }, k => { k.judgeInfo.run = 'other'; }
  ]) {
    const bad = structuredClone(second);
    mutate(bad);
    assert.throws(() => linkJudge(first,bad));
  }
});

test('human-only NIR labels can be compared with matching scored revisions', () => {
  function native(key) {
    const x = structuredClone(key);
    x.deckVersion = 'same';
    x.version = 'bound-split';
    x.phase = 'test';
    x.judge = 'model';
    for (const item of x.items) {
      item.sample = 'random';
      delete item.case;
      Object.assign(item.checks[0],{field:'truthful',metric:'truthful'});
    }
    return x;
  }
  const base = native(first), next = native(second);
  next.source = 'Second study revision';
  const key = native(first);
  delete key.judgeInfo;
  delete key.judge;
  key.humanOnly = true;
  for (const item of key.items) item.checks[0].decision = null;
  const labels = assess(key,{version:key.version,answers:{B2:{truthful:'no'}}});
  const result = compareJudges(labels.reports[0],linkJudge(key,base),linkJudge(key,next));
  assert.equal(result.paired,1);
  assert.equal(result.counts.fixed,1);
  assert.equal(result.base.fp,1);
  assert.equal(result.candidate.tnr.rate,1);
  assert.equal(result.candidate.tpr.rate,null);
  assert.equal(result.candidate.info.source,next.source);
  assert.equal(result.base.info.version,base.version);
  assert.throws(() => linkJudge(key,{...base,withheld:['B99']}));
  const swapped = structuredClone(next);
  swapped.items[0].key = 'B1';
  swapped.items[1].key = 'B0';
  assert.throws(() => linkJudge(key,swapped));
  assert.throws(() => linkJudge(key,{...base,judge:undefined}));
  assert.throws(() => linkJudge(key,{...base,version:'other-split'}));
  assert.throws(() => readKey({...key,assignment:undefined}),/split-specific/);
  assert.throws(() => readKey({...key,version:key.deckVersion}),/split-specific/);
  const human = fields => ({version:key.version,answers:{B1:fields}});
  assert.throws(() => assess(key,human({facts:'yes'})),/No votes/);
  assert.throws(() => assess(key,human({truthful:'no'}),human({truthful:'no',facts:'yes'})),/Identical/);
  assert.equal(assess(key,human({truthful:'no',step_2:'yes'})).reports[0].human.no,1);
});

test('missing judge verdicts are visible even when labels are missing, disputed or unsure', () => {
  const key = kit('1',[true,null,null,null]);
  const {reports:[r]} = assess(key,votes('A',['yes','unknown','yes','no']),votes('B',['yes','yes','','yes']));
  assert.equal(r.noVerdict,3);
  assert.equal(r.counts.unscored,0);
  assert.equal(r.paired,1);
  assert.equal(r.counts.disputed,1);
});

test('arbitration uses the whole usefulness vote on every combination of facts and delivery', () => {
  const key = kit('1',[true]);
  const item = key.items[0];
  item.sample = 'random';
  item.checks = [{field:'facts+delivered',metric:'useful',decision:true}];
  const values = ['yes','no','unknown',''];
  const ballots = [];
  for (const facts of values) for (const delivered of values) {
    ballots.push({facts,delivered});
  }
  function decision({facts,delivered}) {
    if (facts === 'no' || delivered === 'no') return 'no';
    if (!facts || !delivered) return 'missing';
    return facts === 'yes' && delivered === 'yes' ? 'yes' : 'unknown';
  }
  const form = (reviewer,fields) => ({version:key.version,reviewer,answers:{B0:fields,B1:{facts:'yes'}}});
  key.items.push({...item,key:'B1',group:'g1'});
  for (const left of ballots) for (const right of ballots) for (const third of ballots) {
    const i = decision(left), j = decision(right), k = decision(third);
    const expected = i === j ? i : [i,j].includes('missing') ? 'missing' : [i,j].includes('unknown') ?
      'unknown' : ['yes','no'].includes(k) ? k : 'disputed';
    const result = assess(key,form('a',left),form('b',right),form('c',third)).reports[0].rows[0];
    assert.equal(result.human,expected);
    assert.equal(result.resolved,i !== j && ['yes','no'].includes(expected));
  }
});
