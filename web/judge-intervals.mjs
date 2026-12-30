import {clusterBounds} from './statistics.mjs';

// clusterBounds sorts by count and signed sum. Choose the same ordering for
// both directions so swapping the judges exactly negates the finite draws.
function pairedBounds(tasks,net) {
  let reverse = net < 0;
  if (!net) {
    // At a tie, unequal group sizes can still give an asymmetric distribution.
    const sorted = sign => tasks.slice().sort((a,b) => a.count-b.count || sign*(a.sum-b.sum));
    const left = sorted(1), right = sorted(-1);
    const i = left.findIndex((g,i) => g.sum !== -right[i].sum);
    if (i === -1) {
      // The empirical distribution is symmetric. Remove Monte Carlo asymmetry.
      const [low,high] = clusterBounds(tasks);
      const radius = Math.max(-low,high);
      return [-radius,radius];
    }
    reverse = left[i].sum < -right[i].sum;
  }
  if (!reverse) return clusterBounds(tasks);
  const [low,high] = clusterBounds(tasks.map(({sum,count}) => ({sum:-sum,count})));
  return [-high || 0,-low || 0];
}

export function pairedRateDelta(paired,human) {
  // Keep the per-answer denominator, including pairs with no change. Draw
  // whole groups so a repeated input never supplies independent evidence.
  const byGroup = new Map();
  let n = 0, net = 0;
  for (const row of paired) {
    if (row.human !== human) continue;
    const value = Number(row.change === 'fixed') - Number(row.change === 'regressed');
    const task = byGroup.get(row.group) ?? {sum:0,count:0};
    task.sum += value;
    task.count++;
    byGroup.set(row.group,task);
    n++;
    net += value;
  }
  const groups = byGroup.size, tasks = [...byGroup.values()];
  let interval = null, reason = null;
  if (!n) reason = 'no pairs';
  else if (groups < 2) reason = 'one group';
  else {
    // A point mass does not establish certainty, even for unanimous verdicts.
    const varied = tasks.some(t => t.sum*n !== net*t.count);
    const bounds = varied && pairedBounds(tasks,net);
    if (bounds && bounds[0] < bounds[1]) interval = bounds;
    else reason = 'no spread';
  }
  return {n,groups,delta:n ? net/n : null,interval,reason,
    method:interval ? 'paired cluster bootstrap' : null, smallSample:groups > 0 && groups < 20};
}
