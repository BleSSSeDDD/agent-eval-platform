// Only the packaged sample reports are available on GitHub Pages.
let loaded;

async function fixtures() {
  const [reports, views] = await Promise.all(['demo','studio'].map(async name => {
    const response = await fetch('./' + name + '.json');
    if (!response.ok) throw Error('Could not open the demo reports.');
    return response.json();
  }));
  return {runs:reports.runs, ...views};
}

function missing() {
  throw Object.assign(Error('This selection is not in the demo.'), {status:404});
}

export async function preview(path) {
  if (path === 'config') return {};
  const {runs, analytics, traces} = await (loaded ??= fixtures().catch(error => {
    loaded = null;
    throw error;
  }));
  if (path === 'runs') return runs;
  const [route, query] = path.split('?');
  const params = new URLSearchParams(query);
  if (route === 'analytics') {
    const baseline = params.get('baseline_id');
    const dataset = params.get('dataset_id');
    const report = [...runs].reverse().find(r =>
      (!baseline || r.id === baseline) && (!dataset || r.dataset_id === dataset));
    if (!report) missing();
    return JSON.stringify(analytics[report.id]);
  }
  const run = runs.find(r => route === 'traces/' + r.id);
  if (!run) missing();
  const text = (params.get('q') || '').toLowerCase();
  const filter = params.get('filter');
  const items = traces[run.id].filter(row =>
    row.id.toLowerCase().includes(text) &&
    (filter !== 'failed' || !row.passed) &&
    (filter !== 'errors' || row.error || row.judge_error));
  const id = params.get('case_id');
  const trace = id ? items.find(row => row.id === id) : items[0];
  if (id && !trace) missing();
  return {items, trace, matched:items.length, offset:0, limit:30};
}
