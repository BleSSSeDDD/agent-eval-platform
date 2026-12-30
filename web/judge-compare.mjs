// Match decisions to the original ballot's codes. Neither raw evidence nor
// organizer-only case IDs are copied into the exported comparison.
import {judgeInfo,outcome,readKey,summarize} from './judgments.mjs';
import {pairedRateDelta} from './judge-intervals.mjs';

export function versionName(info) {
  const title = info.evaluatorName ? info.evaluatorName + ' v' + info.evaluatorVersion : info.model;
  return title + ' · ' + info.run.slice(0,8);
}

export function linkJudge(original,candidate) {
  readKey(original);
  readKey(candidate);
  const info = judgeInfo(candidate);
  if (!info) throw Error('Choose a scored organizer key with a judge version.');
  if (!original.assignment || !candidate.assignment) {
    throw Error('Comparison needs versioned keys. Export a new kit before collecting reviews.');
  }
  const studio = original.items[0].sample === 'run';
  const metric = studio ? 'answer' : 'truthful';
  const withheld = new Set(original.withheld);
  if (original.assignment !== candidate.assignment ||
      (original.phase ?? 'audit') !== (candidate.phase ?? 'audit') ||
      original.deckVersion !== candidate.deckVersion ||
      (!studio && (!original.deckVersion || !candidate.judge || original.version !== candidate.version)) ||
      withheld.size !== (candidate.withheld?.length ?? 0) ||
      candidate.withheld?.some(code => !withheld.has(code)) ||
      original.items.length !== candidate.items.length || original.excluded !== candidate.excluded) {
    throw Error('Different evidence, instructions or split. Use the same cases and recorded answers.');
  }
  const error = 'Card identities, groups or criteria do not match.';
  const identity = item => studio ? item.case : item.key;
  const indexed = new Map(candidate.items.map(item => [identity(item),item]));
  const groups = new Map(), reverse = new Map(), decisions = new Map();
  for (const card of original.items) {
    const id = identity(card), other = indexed.get(id);
    if (typeof id !== 'string' || !id || !other || other.track !== card.track ||
        other.sample !== card.sample || (card.sample === 'run') !== studio ||
        (card.category && other.category && card.category !== other.category) ||
        (!studio && card.group !== other.group) ||
        !card.checks.some(c => c.metric === metric)) throw Error(error);
    indexed.delete(id);
    // Group names may differ following shuffling. Only a bijection is valid.
    if ((groups.has(card.group) && groups.get(card.group) !== other.group) ||
        (reverse.has(other.group) && reverse.get(other.group) !== card.group)) throw Error(error);
    groups.set(card.group,other.group);
    reverse.set(other.group,card.group);
    const check = other.checks.find(c => c.metric === metric);
    if (!check) throw Error(error);
    decisions.set(card.key,check.decision);
  }
  return {info:{...info,source:candidate.source,version:candidate.version},metric,decisions};
}

const correct = status => status === 'tp' || status === 'tn';

function compareRow(row,base,candidate) {
  const {key,human,group} = row;
  if (!base.decisions.has(key) || !candidate.decisions.has(key)) throw Error('Missing card in comparison.');
  const left = base.decisions.get(key), right = candidate.decisions.get(key);
  const before = outcome(human,left), after = outcome(human,right);
  let change;
  if (!['yes','no'].includes(human)) change = 'unresolved';
  else if (left === null || right === null) change = 'unscored';
  else if (left === right) change = 'unchanged';
  else change = correct(after) ? 'fixed' : 'regressed';
  return {key,group,category:row.category,human,third:row.third,left,right,before,after,change};
}

function rates(rows,field) {
  const {tpr,tnr,counts:{tp,tn,fp,fn}} = summarize(rows.map(r => ({
    group:r.group,human:r.human,status:r[field]
  })));
  return {tp,tn,fp,fn,tpr,tnr};
}

export function compareJudges(report,base,candidate) {
  if (base.info.run === candidate.info.run) throw Error('Choose two different judge runs.');
  if (base.metric !== report.metric || candidate.metric !== report.metric) throw Error('Different review criteria.');
  const rows = report.rows.map(row => compareRow(row,base,candidate));
  const counts = {fixed:0,regressed:0,unchanged:0,unscored:0,unresolved:0};
  for (const row of rows) counts[row.change]++;
  // Pairwise complete observations only. A timeout is never a correction.
  const definite = rows.filter(r => r.change !== 'unresolved');
  const paired = definite.filter(r => r.change !== 'unscored');
  function side(info,field,decision) {
    const total = definite.length;
    const scored = definite.filter(r => r[decision] !== null).length;
    const missing = rows.filter(r => r[decision] === null).length;
    return {info, missing, coverage:{scored,total,rate:total ? scored/total : null}, ...rates(paired,field)};
  }
  const left = side(base.info,'before','left'), right = side(candidate.info,'after','right');
  return {
    sample:report.sample,track:report.track,metric:report.metric,
    base:left, candidate:right, coverageDropped:right.coverage.scored < left.coverage.scored,
    deltas:{tpr:pairedRateDelta(paired,'yes'), tnr:pairedRateDelta(paired,'no')},
    total:rows.length, paired:paired.length, counts, rows
  };
}
