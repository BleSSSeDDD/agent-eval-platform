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
