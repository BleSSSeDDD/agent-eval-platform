import { bootstrap, pairedInterval, leaveOneFamilyOut } from './statistics.mjs';

self.onmessage = ({ data }) => {
  const { rows, left, right, field, recompute } = data;
  const args = [rows, left, right, field, recompute];
  self.postMessage({
    ...pairedInterval(...args, data.unit),
    bootstrap,
    sensitivity: leaveOneFamilyOut(...args)
  });
};
