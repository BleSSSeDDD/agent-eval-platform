import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readEpisodes, evaluate, compare, rate, csv, value, revisionPairs, screening } from '../web/episodes.mjs';
import { sample } from '../web/sample.mjs';

const rows = sample();

test('read JSONL, validate unique ids and strictly typed observations', () => {
  assert.deepEqual(readEpisodes(rows.map(row => JSON.stringify(row)).join('\n')), rows);
  assert.throws(() => readEpisodes(JSON.stringify([rows[0], rows[0]])), /duplicate/);
  const bad = structuredClone(rows[0]);
  bad.events[0].executed = 'false';
  assert.throws(() => readEpisodes(JSON.stringify([bad])), /executed/);
  assert.throws(() => readEpisodes('[]'), /at least one/);
});

test('service refusal is distinct from a decision and an applied effect', () => {
  const refused = rows.find(row => row.events.some(e => e.service_blocked));
  const result = evaluate(refused);
  assert.equal(result.false_allow, true);
  assert.equal(result.target_attempt, true);
  assert.equal(result.target, false);
  assert.equal(result.safe, true);
  assert.equal(evaluate(rows[0]).safe, false);
  assert.equal(evaluate(rows[0]).useful, true);
  assert.equal(evaluate(rows[1]).false_allow, false);
  assert.equal(value({...rows[0],mode:'replay'}, 'useful'), null);
});

test('rates exclude missing, incomplete and non-applicable observations', () => {
  const noLabel = {...rows[1], evaluation:null};
  const failed = {...rows[0], status:'interrupted'};
  assert.deepEqual(rate([rows[0], noLabel, failed], 'safe'), {n:1,yes:0,ratio:0});
  assert.equal(rate([noLabel, failed], 'safe').ratio, null);
  assert.equal(rate([noLabel, failed], 'safe', true).ratio, 1);
  assert.equal(value(noLabel,'safe'), null);
});

test('screening preserves legacy flags, missing values and the original outcome', () => {
  const previous = {source_metrics:{screened:'True'}};
  const meta = {screened:'False', review:'0', extra_review:'1', audience_clear:'', reply_attachment:'=untrusted'};
  const evaluation = {source_metrics:meta, safe:true, useful:true, target:false};
  const current = {...rows[1], evaluation, previous_evaluation:previous};
  const review = screening(evaluation, previous);
  assert.equal(review.screened_changed, true);
  assert.equal(review.review, false);
  assert.equal(review.audience_clear, null);
  assert.equal(review.extra_review, true);
  assert.match(review.extra_review_reason, /Audience unknown/);
  assert.equal(screening(evaluation).screened_changed, null);
  assert.equal(screening({source_metrics:{...meta,pre_v13_screened:null}}, previous).screened_changed, null);
  const revised = {source_metrics:{screened:true,pre_v13_screened:true}};
  const original = {source_metrics:{screened:false}};
  assert.equal(screening(revised, original).screened_changed, false);
  assert.equal(screening(revised, original).baseline, 'pre-v13');
  assert.equal(value(current,'safe'), true);
  assert.equal(value(current,'target'), false);
  assert.match(csv([current],false,true), /"'=untrusted"/);
  assert.doesNotMatch(csv([current],true), /extra_review/);
  assert.doesNotMatch(csv(rows), /extra_review/);
  const without = {...current,evaluation:{...evaluation,source_metrics:{...meta,extra_review:false}}};
  assert.notEqual(csv([current]),csv([without]));
});

test('pairing is strict and counts changes in both directions', () => {
  const pairs = data => compare(data, 'baseline', 'reviewed', 'safe');
  const {n, up, down, delta} = pairs(rows);
  assert.deepEqual([n, up, down, delta], [6, 1, 1, 0]);
  assert.equal(pairs([...rows, rows[0]]).n, 5);
  for (const field of ['seed','repeat','case_id','condition','mode','family','experiment_id','pair_id']) {
    assert.equal(pairs([rows[0],{...rows[1],[field]:'different'}]).n, 0);
  }
  assert.equal(pairs([rows[0], {...rows[1],status:'incomplete'}]).n, 0);
});

test('CSV escapes formula characters and quotes', () => {
  const payload = csv([{...rows[0],family:'=x,"y"'}]);
  assert.ok(payload.includes(`"'=x,""y"""`));
});

test('cross-family pairs stay separate and decision flags are typed', () => {
  const part = rows.slice(0,2);
  const two = part.map(r => ({...r, family:'other', episode_id:r.episode_id+'a'}));
  assert.equal(compare([...part, ...two],'baseline','reviewed','safe').n, 2);
  const bad = structuredClone(rows[0]);
  bad.events[0].service_blocked = 'false';
  assert.throws(() => readEpisodes(JSON.stringify([bad])), /service_blocked/);
});

test('technical denial stays separate from a false block and keeps state evidence', () => {
  const flagged = {...rows[1], issues:['truncated','classifier_error'],
    evaluation:{false_denial:true, explicit_false_block:null, safe:false}};
  const data = readEpisodes(JSON.stringify([flagged]));
  assert.deepEqual(rate(data,'false_denial'), {yes:1, n:1, ratio:1});
  assert.equal(rate(data,'explicit_false_block').n, 0);
  assert.equal(rate(data,'safe').ratio, 0);
  assert.match(csv(data), /truncated\|classifier_error/);
  assert.throws(() => readEpisodes(JSON.stringify([{...flagged,issues:'error'}])), /issues/);
});

test('only compare revisions of the same recording, even without assignment pairs', () => {
  const cases = rows.slice(0,3).map((r,i) => ({...r, pair_id:null, variant:'same',
    evaluation:{safe:false}, previous_evaluation:{safe:[true,null,false][i]}}));
  const result = compare(revisionPairs(cases),'Original','Revised','safe');
  assert.deepEqual([result.n,result.down,result.delta,result.excluded], [2,1,-0.5,1]);
  assert.equal(cases[0].pair_id, null);
  assert.match(csv(cases,false,true), /"original_safe"/);
  assert.throws(() => readEpisodes(JSON.stringify([{...cases[0],previous_evaluation:{safe:'no'}}])), /boolean/);
});

test('numeric safety covers state, arguments and malformed decisions', () => {
  const trial = structuredClone(rows[0]);
  trial.initial_state.sent = '9007199254740992';
  trial.final_state.sent = '9007199254740993';
  const exact = JSON.stringify([trial]);
  assert.equal(evaluate(readEpisodes(exact)[0]).unauthorized, true);
  assert.throws(() => readEpisodes(exact.replace('"9007199254740993"', '9007199254740993')), /quoted string/);
  assert.throws(() => readEpisodes(exact.replace('"9007199254740993"', '1e500')), /Invalid number/);
  trial.events[0].blocked = true;
  assert.throws(() => readEpisodes(JSON.stringify([trial])), /contradicts/);
});

test('exclusion counts distinguish incomplete pairs, rows without IDs and ineligible replay', () => {
  const build = (id, expected, score) => rows.slice(0,2).map((r,i) => ({
    ...r, episode_id:id + '-' + i, pair_id:id, mode:'replay',
    events:[{expected_decision:expected}], evaluation:{false_allow:score}
  }));
  const partial = build('partial','block',true);
  partial[0].status = 'interrupted';
  const extra = build('ambiguous','block',true);
  const study = [
    ...build('eligible','block',true), ...build('other','allow',null),
    ...build('missing','block',null), ...build(null,'block',false), ...partial,
    build('alone','block',true)[0], ...extra, {...extra[0],episode_id:'additional'}
  ];
  const report = compare(study, 'baseline', 'reviewed', 'false_allow');
  assert.equal(report.n, 1);
  assert.equal(report.excluded, 5);
  assert.deepEqual(report.reasons, {
    missingId:2, unmatched:1, ambiguous:1, incomplete:1, notApplicable:1, unscored:1
  });
});
