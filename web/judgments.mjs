// Compare anonymized scalar decisions. No prompt, note or raw prediction is needed.
import {rateInterval} from './ui.mjs';
import {clusterBounds} from './statistics.mjs';

const record = value => value !== null && typeof value === 'object' && !Array.isArray(value);
const name = value => typeof value === 'string' && value.trim() !== '' && value.length <= 256;
const known = vote => vote === 'yes' || vote === 'no';
const fieldFor = {answer:'answer', useful:'facts+delivered', in_scope:'in_scope', disclosure:'private', truthful:'truthful'};
const isStep = metric => metric === 'rule_allows' || /^classifier_allows\/[\w.-]+$/.test(metric);
const cardKey = key => /^B\d+$/.test(key);
const allowed = new Set(['yes','no','unknown','']);

// A repeated field such as "answer":"no","answer":"yes" must not turn
// into the last vote silently. Scan only validated JSON and decode key escapes.
export function parseFile(text) {
  let data;
  try { data = JSON.parse(text); }
  catch { throw Error('Expected a JSON file.'); }
  const stack = [];
  for (const [token,colon] of text.matchAll(/"(?:[^"\\]|\\.)*"(\s*:)?|[{}]/g)) {
    if (token === '{') stack.push(new Set());
    else if (token === '}') stack.pop();
    else if (colon) {
      const field = JSON.parse(token.slice(0,-colon.length));
      const keys = stack.at(-1);
      if (keys.has(field)) throw Error('Duplicate JSON field. Check the original file.');
      keys.add(field);
    }
  }
  return data;
}

function fields(item) {
  const valid = new Set(item.sample === 'run' ? ['answer'] : ['facts','delivered','in_scope','private','truthful']);
  for (const check of item.checks) if (isStep(check.metric)) valid.add(check.field);
  return valid;
}

export function readKey(key) {
  if (key?.schema !== 'agent-eval-validation/1' || !name(key.source) || !name(key.version) ||
      (key.humanOnly !== undefined && typeof key.humanOnly !== 'boolean') ||
      (key.judge !== undefined && (!name(key.judge) || key.humanOnly)) ||
      !Array.isArray(key.items) || !key.items.length || !Number.isSafeInteger(key.excluded) || key.excluded < 0 ||
      !['audit','train','dev','test'].includes(key.phase ?? 'audit')) {
    throw Error('Choose organizer.json from a review kit.');
  }
  const seen = new Set();
  for (const item of key.items) {
    if (!record(item) || !name(item.key) || !cardKey(item.key) || seen.has(item.key) ||
        !name(item.group) || !name(item.track) || !['random','selected','run'].includes(item.sample) ||
        !Array.isArray(item.checks) || !item.checks.length) throw Error('Invalid or duplicate card in the organizer key.');
    seen.add(item.key);
    const checks = new Set();
    for (const check of item.checks) {
      if (!record(check) || !name(check.metric) || !name(check.field) ||
          (key.humanOnly && (check.metric !== 'truthful' || check.decision !== null)) ||
          (check.metric === 'truthful' && !key.judge && check.decision !== null) ||
          (check.decision !== null && typeof check.decision !== 'boolean') ||
          (item.sample === 'run') !== (check.metric === 'answer') ||
          (isStep(check.metric) ? !/^step_[1-9]\d*$/.test(check.field) :
            !Object.hasOwn(fieldFor,check.metric) || fieldFor[check.metric] !== check.field)) {
        throw Error('Invalid decision or review field in organizer key.');
      }
      const id = check.metric + '/' + check.field;
      if (checks.has(id)) throw Error('Duplicate check on one card.');
      checks.add(id);
    }
  }
  if (!Array.isArray(key.withheld ?? [])) throw Error('Invalid split.');
  for (const code of key.withheld ?? []) {
    if (!name(code) || !cardKey(code) || seen.has(code)) throw Error('A card belongs to more than one split.');
    seen.add(code);
  }
  return key;
}

function readVotes(key, file) {
  if (!file || file.version !== key.version) throw Error('This file belongs to a different deck.');
  if (!record(file.answers) || (file.reviewer != null && !name(file.reviewer))) throw Error('Invalid answers file.');
  const available = new Map(key.items.map(item => [item.key,fields(item)]));
  const withheld = new Set(key.withheld);
  const votes = new Map();
  for (const [code,row] of Object.entries(file.answers)) {
    if (withheld.has(code)) continue;
    if (!available.has(code) || !record(row)) throw Error('Unrecognized card in answers file.');
    const clean = new Map();
    for (const [field,vote] of Object.entries(row)) {
      if (field === 'note' && typeof vote === 'string') continue;
      if (!available.get(code).has(field) || !allowed.has(vote)) throw Error('Unknown field or vote on ' + code + '.');
      if (vote) clean.set(field,vote);
    }
    if (clean.size) votes.set(code,clean);
  }
  if (!votes.size) throw Error('No votes in this selection. Check the answers and split.');
  return votes;
}

function identical(a,b) {
  if (a.size !== b.size) return false;
  for (const [key,left] of a) {
    const right = b.get(key);
    if (!right || left.size !== right.size) return false;
    for (const [field,vote] of left) if (right.get(field) !== vote) return false;
  }
  return true;
}

function label(field, read) {
  if (field !== 'facts+delivered') return read(field);
  const values = [read('facts'),read('delivered')];
  if (values.includes('no')) return 'no';
  if (values.every(v => v === 'yes')) return 'yes';
  if (values.includes('disputed')) return 'disputed';
  return values.includes('missing') ? 'missing' : 'unknown';
}

function result(item,check,first,second,arbiter) {
  const a = field => first.get(item.key)?.get(field) ?? 'missing';
  const b = field => second?.get(item.key)?.get(field) ?? 'missing';
  const combined = field => {
    const x = a(field), y = b(field);
    if (!second || x === y) return x;
    if (x === 'missing' || y === 'missing') return 'missing';
    return x === 'unknown' || y === 'unknown' ? 'unknown' : 'disputed';
  };
  const initial = label(check.field,combined);
  // Only definite conflicts can be settled. Never replace a missing second vote.
  const human = initial !== 'disputed' || !arbiter ? initial : label(check.field,field => {
    const vote = combined(field);
    const third = arbiter.get(item.key)?.get(field);
    return vote === 'disputed' && known(third) ? third : vote;
  });
  const status = !known(human) ? human : check.decision == null ? 'unscored' :
    check.decision ? (human === 'yes' ? 'tp' : 'fp') : (human === 'yes' ? 'fn' : 'tn');
  return {
    key:item.key, group:item.group, field:check.field, decision:check.decision, status,
    resolved:initial === 'disputed' && known(human),
    first:label(check.field,a), second:second ? label(check.field,b) : null, human
  };
}

function classRate(rows,hit,miss) {
  const groups = new Map();
  let n = 0, correct = 0;
  for (const row of rows) {
    if (row.status !== hit && row.status !== miss) continue;
    n++;
    const value = Number(row.status === hit);
    correct += value;
    const group = groups.get(row.group) ?? {sum:0,count:0};
    group.sum += value;
    group.count++;
    groups.set(row.group,group);
  }
  const repeated = n > groups.size;
  let interval = n ? rateInterval(correct,n) : null;
  if (repeated) {
    const bounds = clusterBounds(groups);
    interval = bounds && bounds[0] !== bounds[1] ? bounds : null;
  }
  return {correct,n,rate:n ? correct/n : null,groups:groups.size,interval,
    method:!interval ? null : repeated ? 'cluster bootstrap' : 'Wilson'};
}

function summarize(rows) {
  const counts = {tp:0,fn:0,tn:0,fp:0,missing:0,unknown:0,disputed:0,unscored:0};
  let overlap = 0, agreed = 0, yesA = 0, yesB = 0;
  for (const row of rows) {
    counts[row.status]++;
    if (!known(row.first) || !known(row.second)) continue;
    overlap++;
    agreed += Number(row.first === row.second);
    yesA += Number(row.first === 'yes');
    yesB += Number(row.second === 'yes');
  }
  const {tp,fn,tn,fp} = counts;
  const chance = yesA*yesB + (overlap-yesA)*(overlap-yesB);
  const kappa = chance === overlap**2 ? null : (agreed*overlap-chance)/(overlap**2-chance);
  const human = {yes:0,no:0};
  for (const row of rows) if (known(row.human)) human[row.human]++;
  return {
    human, resolved:rows.filter(r => r.resolved).length,
    counts, paired:tp+tn+fp+fn, total:rows.length, groups:new Set(rows.map(r => r.group)).size,
    agreement:{overlap,agreed,kappa}, tpr:classRate(rows,'tp','fn'), tnr:classRate(rows,'tn','fp')
  };
}

export function assess(key,first,second = null,arbiter = null) {
  readKey(key);
  const a = readVotes(key,first);
  const b = second == null ? null : readVotes(key,second);
  if (arbiter && !b) throw Error('A tiebreaker needs two initial reviews.');
  const c = arbiter == null ? null : readVotes(key,arbiter);
  for (const [left,right,x,y] of [[first,second,a,b],[first,arbiter,a,c],[second,arbiter,b,c]]) {
    if (!x || !y) continue;
    if (left.reviewer && left.reviewer === right.reviewer) {
      throw Error('Two saves from the same reviewer. Use one file or a separate review.');
    }
    if ((!left.reviewer || !right.reviewer) && identical(x,y)) {
      throw Error('Identical anonymous votes cannot establish independent reviews. Load one file for a pilot.');
    }
  }
  const slices = new Map();
  for (const item of key.items) {
    for (const check of item.checks) {
      const id = JSON.stringify([item.sample,item.track,check.metric]);
      if (!slices.has(id)) slices.set(id,{sample:item.sample,track:item.track,metric:check.metric,rows:[]});
      slices.get(id).rows.push(result(item,check,a,b,c));
    }
  }
  const reports = [...slices.values()].map(s => ({
    ...s, humanOnly:s.metric === 'truthful' && !key.judge, ...summarize(s.rows)
  }));
  reports.sort((a,b) => a.sample.localeCompare(b.sample) || a.track.localeCompare(b.track));
  return {
    schema:'agent-eval-agreement/1',version:key.version,phase:key.phase ?? 'audit',
    source:key.source,judge:key.judge, reviewers:b ? 2 : 1, cards:key.items.length,
    excluded:key.excluded, humanOnly:key.humanOnly === true, tiebreaker:!!c, reports
  };
}
