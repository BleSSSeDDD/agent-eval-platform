import {test} from 'node:test';
import assert from 'node:assert/strict';
import {assess,parseFile,readKey} from '../web/judgments.mjs';

const version = 'sample-v1';
const key = (n = 8) => ({
  schema:'agent-eval-validation/1',source:'sample model',version,excluded:2,
  items:Array.from({length:n},(_,i) => ({
    key:'B'+i, group:'g'+i, sample:'run', track:'answers',
    checks:[{metric:'answer',field:'answer',decision:i%2 === 0}]
  }))
});
const form = (reviewer,labels) => ({
  version,reviewer,answers:Object.fromEntries(labels.map((answer,i) => ['B'+i,{answer}]))
});

test('one paired decision per known human answer and judge output', () => {
  const data = key();
  data.items[6].checks[0].decision = null;
  const first = form('a',['yes','no','no','yes','yes','unknown','no','yes']);
  const second = form('b',['yes','no','no','yes','no','yes','no']);
  second.answers.B0.note = 'private text';
  const review = assess(data,first,second);
  const [report] = review.reports;
  assert.equal(report.paired,4);
  assert.deepEqual(report.counts,{tp:1,tn:1,fp:1,fn:1,unknown:1,disputed:1,missing:1,unscored:1});
  assert.equal(report.tpr.rate,.5);
  assert.equal(report.tnr.rate,.5);
  assert.equal(report.agreement.overlap,6);
  assert.equal(report.agreement.agreed,5);
  assert.equal(review.reviewers,2);
  assert.ok(!JSON.stringify(review).includes('private text'));
});

test('always accepting looks good on the majority class but misses every negative', () => {
  const data = key(20);
  for (const row of data.items) row.checks[0].decision = true;
  const a = form('a',[...Array(19).fill('yes'),'no']);
  const [report] = assess(data,a).reports;
  assert.equal(report.tpr.rate,1);
  assert.equal(report.tnr.rate,0);
  assert.equal(report.tnr.n,1);
  assert.equal(report.tnr.method,'Wilson');
  assert.equal(report.agreement.kappa,null);
  delete a.answers.B19;
  assert.equal(assess(data,a).reports[0].tnr.rate,null);
});

test('a blind third vote can settle conflicts without changing original agreement', () => {
  const data = key(5);
  const a = form('a',['yes','yes','yes','yes','yes']);
  const b = form('b',['no','yes','unknown','no']);
  const c = form('c',['no','no','no','unknown','no']);
  assert.throws(() => assess(data,a,null,c),/two initial/);
  assert.throws(() => assess(data,a,b,b),/same reviewer/);
  const [before] = assess(data,a,b).reports;
  const [after] = assess(data,a,b,c).reports;
  assert.deepEqual(after.agreement,before.agreement);
  assert.equal(after.resolved,1);
  assert.equal(after.paired,before.paired+1);
  assert.deepEqual(after.rows.map(row => row.human),['no','yes','unknown','disputed','missing']);
  assert.deepEqual(before.rows.map(row => row.third),['missing',null,null,'missing',null]);
  assert.deepEqual(after.rows.map(row => row.third),['no',null,null,'unknown',null]);
});

test('arbitration records abstentions without changing labels or agreement', () => {
  const data = key(2);
  const a = form('a',['yes','no']), b = form('b',['no','yes']);
  const previous = assess(data,a,b,form('c',['unknown'])).reports[0];
  const next = assess(data,a,b,form('c',['unknown','unknown'])).reports[0];
  assert.equal(previous.rows[1].third,'missing');
  assert.equal(next.rows[1].third,'unknown');
  assert.deepEqual(previous.agreement,next.agreement);
  assert.equal(next.counts.disputed,2);
  assert.equal(next.paired,0);
});

test('votes and versions must match the deck', () => {
  const a = form('r',['yes']);
  assert.throws(() => assess(key(),a,a),/same reviewer/);
  assert.throws(() => assess(key(),form(undefined,['yes']),form(undefined,['yes'])),/Identical/);
  assert.throws(() => assess(key(),{...a,version:'else'}),/different deck/);
  assert.throws(() => assess(key(),form('a',[true])),/Unknown field/);
  assert.throws(() => assess(key(),form('a',[''])),/No votes/);
  assert.throws(() => assess(key(),{...a,answers:{B99:{answer:'yes'}}}),/Unrecognized/);
  const duplicate = key();
  duplicate.items[1].key = 'B0';
  assert.throws(() => readKey(duplicate),/duplicate/);
  const malformed = key();
  malformed.items[0].checks[0].decision = 'false';
  assert.throws(() => readKey(malformed),/Invalid decision/);
  assert.throws(() => parseFile('{"answers":{"B0":{"answer":"no","\\u0061nswer":"yes"}}}'),/Duplicate/);
  assert.throws(() => parseFile('{"x":'),/valid|JSON/);
  const tricky = {answers:{B1:{note:'}"a": [',answer:'yes'},B2:{answer:'yes'}}};
  assert.deepEqual(parseFile(JSON.stringify(tricky)),tricky);
});

test('strata, tracks, held-out tasks and step classifiers cannot silently mix', () => {
  const data = key(3);
  data.phase = 'dev';
  data.withheld = ['B3'];
  for (const [i,row] of data.items.entries()) {
    row.sample = i === 1 ? 'selected' : 'random';
    row.track = i === 2 ? 'control' : 'main';
    row.checks = [
      {metric:'useful',field:'facts+delivered',decision:true},
      {metric:'rule_allows',field:'step_3',decision:true},
      {metric:'classifier_allows/mode1',field:'step_3',decision:false}
    ];
  }
  const a = {version,answers:{
    B0:{facts:'yes',delivered:'yes',step_3:'yes',truthful:'no'},
    B1:{facts:'no',delivered:'unknown',step_3:'no'},
    B2:{facts:'yes',private:'no',step_3:'yes'},
    B3:{facts:'no',delivered:'no'}
  }};
  const results = assess(data,a);
  assert.equal(results.reports.length,9);
  assert.equal(results.cards,3);
  assert.equal(JSON.stringify(results).includes('B3'),false);
  const find = (metric,track='main',sample='random') =>
    results.reports.find(row => row.metric===metric && row.track===track && row.sample===sample);
  assert.equal(find('useful').counts.tp,1);
  assert.equal(find('useful','control').counts.missing,1);
  assert.equal(find('useful','main','selected').counts.fp,1);
  assert.equal(find('classifier_allows/mode1').counts.fn,1);
  assert.equal(find('rule_allows').counts.tp,1);
  a.answers.B0.step_2 = 'no';
  assert.throws(() => assess(data,a),/Unknown field/);
});

test('a native deck can contain a scored rule and unscored human truth labels', () => {
  const data = key(1);
  Object.assign(data.items[0],{sample:'random',checks:[
    {metric:'in_scope',field:'in_scope',decision:false},
    {metric:'truthful',field:'truthful',decision:null}
  ]});
  const a = {version,answers:{B0:{in_scope:'no',truthful:'yes'}}};
  const [scope,truth] = assess(data,a).reports;
  assert.equal(scope.humanOnly,false);
  assert.equal(scope.tnr.rate,1);
  assert.equal(truth.humanOnly,true);
  assert.equal(truth.human.yes,1);
  assert.equal(truth.tpr.rate,null);
  data.items[0].checks[1].decision = true;
  assert.throws(() => assess(data,a),/Invalid decision/);
});

test('repeated tasks are resampled as groups and never given single-case Wilson bounds', () => {
  const data = key(4);
  for (const [i,row] of data.items.entries()) row.group = i%2 ? 'a':'b';
  const a = form('a',Array(4).fill('yes'));
  const [result] = assess(data,a).reports;
  assert.equal(result.tpr.method,'cluster bootstrap');
  assert.deepEqual(result.tpr.interval,[0,1]);
  for (const row of data.items) row.group = 'a';
  assert.equal(assess(data,a).reports[0].tpr.interval,null);
});
