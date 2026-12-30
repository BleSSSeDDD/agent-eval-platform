import {test} from 'node:test';
import assert from 'node:assert/strict';
import {snapshot} from '../web/judge-history.mjs';
import {errorGroups} from '../web/error-analysis.mjs';

const metric = 'answer';
const report = {metric,sample:'run',track:'answers',rows:[
  {key:'B1',category:'Math',human:'yes',status:'fn',decision:false,first:'yes',second:'yes'},
  {key:'B2',category:'Math',human:'no',status:'fp',decision:true,first:'no',second:'no'},
  {key:'B3',category:'Search',human:'no',status:'unscored',decision:null,first:'no',second:'no'},
  {key:'B4',category:'Search',human:'missing',status:'missing',decision:null,first:'missing',second:'missing'}
]};
const data = {phase:'audit',assignment:'frozen',reviewers:2,version:'form',reports:[report]};
const judge = run => ({info:{run}});
const pair = {...report,base:judge('old'),candidate:judge('new'),rows:report.rows.map((r,i) =>
  ({...r,before:r.status,after:['tp','fp','tn','missing'][i],
    left:r.decision,right:i<2,change:['fixed','unchanged','unscored','unresolved'][i]}))};

test('separate cohorts for changed votes, cases, phases and late disputes',async () => {
  const saved = await snapshot(data,pair,'April');
  const reordered = await snapshot(data,{...pair,rows:pair.rows.toReversed()},'May');
  assert.equal(saved.id,reordered.id);
  const next = await snapshot(data,{...pair,candidate:judge('new-2')},'May');
  assert.equal(saved.cohort,next.cohort);
  assert.notEqual(saved.id,next.id);
  for (const change of [
    s => { s.phase='test'; },
    s => { s.assignment='other'; },
    s => { s.reports[0].rows[3].first='yes'; },
    s => { s.reports[0].rows[0].second='no'; s.reports[0].rows[0].resolved=true; }
  ]) {
    const changed = structuredClone(data);
    change(changed);
    assert.notEqual((await snapshot(changed,pair,'July')).cohort,saved.cohort);
  }
  const different = structuredClone(pair);
  different.rows[0].change = 'unscored';
  assert.notEqual((await snapshot(data,different,'August')).cohort,saved.cohort);
  assert.doesNotMatch(JSON.stringify(saved),/B1|Math|"first"|"rows"|"human"/);
});

test('exchanging whole ballots preserves the comparison, swapping one disagreement does not',async () => {
  const study = structuredClone(data);
  const [a,b] = study.reports[0].rows;
  a.second = 'no';
  b.second = 'yes';
  const swap = row => { [row.first,row.second] = [row.second,row.first]; };
  const original = await snapshot(study,pair,'Original');
  swap(a);
  assert.notEqual((await snapshot(study,pair,'One card')).cohort,original.cohort);
  swap(b);
  study.reports[0].rows.reverse();
  const exchanged = await snapshot(study,{...pair,rows:pair.rows.toReversed()},'Exchanged');
  assert.equal(exchanged.id,original.id);
  const reversed = await snapshot(study,{...pair,base:pair.candidate,candidate:pair.base},'Reversed');
  assert.equal(reversed.cohort,original.cohort);
  assert.notEqual(reversed.id,original.id);
});

test('third votes and annotation revisions change cohort without exposing review data',async () => {
  const study = {...structuredClone(data),tiebreaker:true};
  const row = study.reports[0].rows[0];
  row.second = 'no';
  const cohorts = new Set();
  for (const third of [null,'missing','unknown','yes','no']) {
    row.third = third;
    cohorts.add((await snapshot(study,pair,'Third vote')).cohort);
  }
  assert.equal(cohorts.size,5);
  const annotation = {id:'review-a',revision:4,status:'draft',updated:null};
  study.annotation = {...annotation,private:'never share'};
  const saved = await snapshot(study,pair,'Draft');
  assert.deepEqual(saved.annotation,annotation);
  assert.doesNotMatch(JSON.stringify(saved),/"third"|never share/);
  assert.ok(!cohorts.has(saved.cohort));
  for (const change of [{revision:5},{id:'review-b'}]) {
    const changed = {...study,annotation:{...annotation,...change}};
    assert.notEqual((await snapshot(changed,pair,'Other')).cohort,saved.cohort);
  }
});

test('browser history distinguishes complete reviews from pilots and pending labels',async () => {
  const complete = {...pair,paired:2,counts:{unresolved:0}};
  assert.equal((await snapshot(data,complete,'Complete')).status,'final');
  for (const [study,comparison] of [
    [{...data,reviewers:1},complete],
    [data,{...complete,paired:0}],
    [data,{...complete,counts:{unresolved:1}}]
  ]) assert.equal((await snapshot(study,comparison,'Draft')).status,'draft');
});

test('missing verdicts are visible but never counted as a classification error',() => {
  const grouped = errorGroups([report,{...report,metric:'useful'}, {...report,humanOnly:true,metric:'truthful'}]);
  assert.equal(grouped.length,4);
  assert.equal(grouped[0].fp,1);
  assert.equal(grouped[0].fn,1);
  assert.equal(grouped[1].missing,2);
  assert.equal(grouped[1].fp,0);
  const [a,b,c,d] = errorGroups([],pair);
  assert.equal(a.fn,1);
  assert.equal(b.fn,0);
  assert.equal(b.fp,1);
  assert.equal(c.missing,2);
  assert.equal(d.tn,0);
});
