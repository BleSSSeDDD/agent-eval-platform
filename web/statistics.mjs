import { compare, value } from './episodes.mjs';
import { rateInterval } from './ui.mjs';

export const bootstrap = {iterations:10000, seed:0x7d35ac29, level:0.95};
const {iterations} = bootstrap;
// Repeated runs of the same task may share prompts, facts and evaluator errors.
const units = new Map([
  ['task', row => JSON.stringify([row.family, row.case_id])],
  ['assignment', row => JSON.stringify([row.experiment_id, row.family, row.case_id])],
  ['family', row => row.family],
  ['experiment', row => row.experiment_id]
]);

function grouped(rows, left, right, metric, recompute, key) {
  const { matched, n, up, down } = compare(rows, left, right, metric, recompute);
  const groups = new Map();
  for (const a of rows) {
    if (a.variant !== left) continue;
    const b = matched.get(a.episode_id);
    if (!b) continue;
    const id = key(a);
    if (!groups.has(id)) groups.set(id, { sum: 0, count: 0 });
    const group = groups.get(id);
    group.sum += Number(value(b, metric, recompute)) - Number(value(a, metric, recompute));
    group.count++;
  }
  return { groups, n, sum: up - down };
}

// Resample whole clusters, including every matched repeat and condition. Keep the
// per-pair weighting of compare() even when tasks have unequal repeat counts.
export function pairedInterval(rows, left, right, metric, recompute = false, unit = 'assignment') {
  if (!units.has(unit)) throw Error('Unknown resampling unit');
  const { groups, n, sum } = grouped(rows, left, right, metric, recompute, units.get(unit));
  const clusters = groups.size;
  const delta = n ? sum / n : null;
  if (clusters < 2) return { clusters, n, delta, low: null, high: null };
  // Keep the same task draws when swapping the baseline and candidate.
  const [low, high] = sampleBounds([...groups.keys()].sort().map(key => groups.get(key)));
  return { clusters, n, delta, low, high };
}

export function classRate(rows, hit, miss) {
  const groups = new Map();
  for (const {status, group} of rows) {
    if (status !== hit && status !== miss) continue;
    const item = groups.get(group) ?? {sum:0, count:0};
    item.sum += Number(status === hit);
    item.count++;
    groups.set(group, item);
  }
  return groupedRate(groups.values());
}

// Runs sends a histogram of group sizes and scores, without IDs or inputs.
// Validation uses one entry per group. Only paired answers in this class count.
export function groupedRate(histogram) {
  let correct = 0, n = 0, groups = 0;
  const entries = Array.from(histogram);
  for (const {sum, count, frequency = 1} of entries) {
    correct += sum * frequency;
    n += count * frequency;
    groups += frequency;
  }
  const repeated = n > groups;
  let interval = null;
  if (!repeated) interval = rateInterval(correct, n);
  else if (groups > 1 && correct && correct < n) {
    const tasks = entries.flatMap(item => Array(item.frequency ?? 1).fill(item));
    const bounds = clusterBounds(tasks);
    if (bounds[0] !== bounds[1]) interval = bounds;
  }
  return {correct, n, rate:n ? correct/n : null, groups, interval,
    method:!interval ? null : repeated ? 'cluster bootstrap' : 'Wilson'};
}

export function clusterBounds(groups) {
  // Codes in a blind deck are assigned after shuffling. Equal summary pairs
  // are interchangeable, so the draws must depend only on their multiset.
  const tasks = [...groups.values()].sort((a,b) => a.count - b.count || a.sum - b.sum);
  return sampleBounds(tasks);
}

function sampleBounds(tasks) {
  const clusters = tasks.length;
  if (clusters < 2) return null;
  const draws = new Float64Array(iterations);
  let seed = bootstrap.seed;
  for (let i = 0; i < iterations; i++) {
    let successes = 0, count = 0;
    for (let j = 0; j < clusters; j++) {
      seed ^= seed << 13;
      seed ^= seed >>> 17;
      seed ^= seed << 5;
      const draw = tasks[Math.floor((seed >>> 0) * clusters / 4294967296)];
      successes += draw.sum;
      count += draw.count;
    }
    draws[i] = successes / count;
  }
  draws.sort();
  const tail = Math.floor(iterations * (1 - bootstrap.level) / 2);
  return [draws[tail], draws[iterations - tail - 1]];
}

export function leaveOneFamilyOut(rows, left, right, metric, recompute = false) {
  const { groups, n, sum } = grouped(rows, left, right, metric, recompute, row => row.family);
  return [...groups.keys()].sort().map(family => {
    const excluded = groups.get(family);
    const remaining = n - excluded.count;
    return { family, n: remaining, delta: remaining ? (sum - excluded.sum) / remaining : null };
  });
}
