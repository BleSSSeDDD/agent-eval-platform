// Compare anonymized scalar decisions. No prompt, note or raw prediction is needed.
import {classRate} from './statistics.mjs';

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

const nativeFields = new Set(['facts','delivered','in_scope','private','truthful']);

export function judgeInfo(key) {
  const info = key.judgeInfo;
  if (info === undefined) return;
  if (!record(info) || !name(info.run) || (key.run && info.run !== key.run) ||
      key.humanOnly || (key.judge && key.judge !== info.model) ||
      (info.model !== null && !name(info.model)) ||
      (info.evaluatorId == null ? !info.model || info.evaluatorName != null || info.evaluatorVersion != null :
        !name(info.evaluatorId) || !name(info.evaluatorName) ||
        !Number.isSafeInteger(info.evaluatorVersion) || info.evaluatorVersion < 1)) {
    throw Error('Invalid judge version in organizer key.');
  }
  const {run,model,evaluatorId,evaluatorName,evaluatorVersion} = info;
  return {run,model,evaluatorId,evaluatorName,evaluatorVersion};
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
  judgeInfo(key);
  for (const field of ['assignment','deckVersion']) {
    if (key[field] !== undefined && !name(key[field])) throw Error('Invalid evidence version.');
  }
  if (key.phase === 'test' && (!key.assignment || !key.deckVersion || key.version === key.deckVersion)) {
    throw Error('Test votes require a split-specific form and key. Regenerate the test kit.');
  }
  for (const item of key.items) {
    if (!record(item) || !name(item.key) || !cardKey(item.key) || seen.has(item.key) ||
        !name(item.group) || !name(item.track) || !['random','selected','run'].includes(item.sample) ||
        (item.category !== undefined && !name(item.category)) ||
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
  const available = new Map(key.items.map(item => [item.key,{
    native:item.sample !== 'run', fields:new Set(item.checks.flatMap(c => c.field.split('+')))
  }]));
  const withheld = new Set(key.withheld);
  const votes = new Map();
  for (const [code,row] of Object.entries(file.answers)) {
    if (withheld.has(code)) continue;
    if (!available.has(code) || !record(row)) throw Error('Unrecognized card in answers file.');
    const clean = new Map();
    const {native,fields} = available.get(code);
    for (const [field,vote] of Object.entries(row)) {
      if (field === 'note' && typeof vote === 'string') continue;
      const ancillary = native && (nativeFields.has(field) ||
        (fields.size === 1 && fields.has('truthful') && /^step_[1-9]\d*$/.test(field)));
      if (!allowed.has(vote) || (!fields.has(field) && !ancillary)) {
        throw Error('Unknown field or vote on ' + code + '.');
      }
      if (vote && fields.has(field)) clean.set(field,vote);
    }
    if (clean.size) votes.set(code,clean);
  }
  if (!votes.size) throw Error('No votes for these criteria. Check the answers and split.');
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
  return values.includes('missing') ? 'missing' : 'unknown';
}

export function outcome(human,decision) {
  return !known(human) ? human : decision == null ? 'unscored' :
    decision ? (human === 'yes' ? 'tp' : 'fp') : (human === 'yes' ? 'fn' : 'tn');
}

function result(item,check,first,second,arbiter) {
  // Agreement and arbitration must refer to the same decision, including useful.
  const read = votes => label(check.field,field => votes.get(item.key)?.get(field) ?? 'missing');
  const a = read(first), b = second ? read(second) : null;
  let human = a, resolved = false, third = null;
  if (second && a !== b) {
    if ([a,b].includes('missing')) human = 'missing';
    else if ([a,b].includes('unknown')) human = 'unknown';
    else {
      third = arbiter ? read(arbiter) : 'missing';
      resolved = known(third);
      human = resolved ? third : 'disputed';
    }
  }
  const status = outcome(human,check.decision);
  return {
    key:item.key, group:item.group, category:item.category ?? item.track,
    field:check.field, decision:check.decision, status,
    resolved, first:a, second:b, third, human
  };
}

export function summarize(rows) {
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
    noVerdict:rows.filter(r => r.decision === null).length,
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
    assignment:key.assignment, deckVersion:key.deckVersion, judgeInfo:judgeInfo(key),
    source:key.source,judge:key.judge, reviewers:b ? 2 : 1, cards:key.items.length,
    excluded:key.excluded, humanOnly:key.humanOnly === true, tiebreaker:!!c, reports
  };
}
