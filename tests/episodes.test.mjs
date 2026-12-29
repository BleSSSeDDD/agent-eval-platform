import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readEpisodes, evaluate, compare, rate, csv, value } from '../web/episodes.mjs';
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
