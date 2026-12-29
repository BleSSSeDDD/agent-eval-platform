import { compare, value } from './episodes.mjs';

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
  const [low, high] = clusterBounds(groups);
  return { clusters, n, delta, low, high };
}

export function clusterBounds(groups) {
  const clusters = groups.size;
  if (clusters < 2) return null;
  // Stable task order and a local xorshift32 seed make reimports reproducible.
  const tasks = [...groups.keys()].sort().map(key => groups.get(key));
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
