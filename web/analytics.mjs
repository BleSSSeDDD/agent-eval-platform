import {percent} from './ui.mjs';

const metrics = {
  pass_rate: 'Pass rate', p95_latency_ms: 'Latency p95', tokens: 'Total tokens',
  cost_usd: 'Cost', errors: 'Errors', coverage: 'Coverage'
};
const rate = key => key === 'pass_rate' || key === 'coverage';
const decimal = new Intl.NumberFormat('en-US', {maximumFractionDigits: 3});
const compact = new Intl.NumberFormat('en-US', {notation: 'compact', maximumSignificantDigits: 3});
const date = stamp => new Date(stamp).toLocaleString(undefined, {dateStyle:'medium', timeStyle:'short'});
const short = id => id.slice(0, 7);
const number = n => n !== 0 && Math.abs(n) < .001 ? n.toExponential(2) : decimal.format(n);
const usd = new Intl.NumberFormat('en-US', {style:'currency', currency:'USD', maximumFractionDigits:8});

function format(key, n, delta = false) {
  if (n == null) return '—';
  if (rate(key)) return delta ? number(n * 100) + ' pp' : percent(n);
  if (key === 'cost_usd') return n && n < 1e-8 ? '$' + n.toExponential(2) : usd.format(n);
  return number(n) + (key === 'p95_latency_ms' ? ' ms' : '');
}

function change(html, run, key) {
  if (!run.delta) return html`<span class="muted">Baseline</span>`;
  const n = run.delta[key];
  if (n == null) return html`<span class="muted">—</span>`;
  const sign = n > 0 ? '+' : n < 0 ? '−' : '';
  const trend = !n ? 'muted' : (n > 0) === rate(key) ? 'better' : 'worse';
  return html`<span class="${trend}">${sign}${format(key, Math.abs(n), true)}</span>`;
}

function source(run) {
  const e = run.experiment;
  if (!e) return '';
  const label = {rescore:'Re-score', retry:'Retry'}[e.kind] || 'Run ' + e.ordinal;
  return `${e.name} · r${e.revision} · ${label}`;
}

function reportLink(run, baseline, filter = 'All') {
  const query = new URLSearchParams({baseline:run.id === baseline.id ? '' : baseline.id, filter});
  return `./#runs/${run.id}?${query}`;
}

function configLabel(group) {
  const evaluator = group.evaluator_id ?
    `${group.evaluator_name} v${group.evaluator_version} · ≥ ${group.evaluator_threshold}` : 'Dataset checks';
  const count = group.count + (group.count === 1 ? ' run' : ' runs');
  return [evaluator, group.judge_model, short(group.dataset_hash), count].filter(Boolean).join(' · ');
}

function controls(html, data) {
  const {datasets, experiments, groups, baseline, runs} = data;
  const options = runs.some(run => run.id === baseline.id) ? runs : [baseline, ...runs];
  const series = new Map();
  for (const rev of experiments) {
    if (!series.has(rev.series_id)) series.set(rev.series_id, []);
    series.get(rev.series_id).push(rev);
  }
  return html`<section class="panel padded filters" aria-label="Comparison filters">
    <label class="field">Dataset<select name="dataset_id">
      ${datasets.map(d => html`<option value="${d.id}">${d.name} · ${short(d.id)}</option>`)}
    </select></label>
    <label class="field">Experiment<select name="experiment">
      <option value="">All experiments &amp; other runs</option>
      ${[...series.values()].map(revs => html`<optgroup label="${revs[0].name}">
        <option value="series_id:${revs[0].series_id}">${revs[0].name} · All revisions</option>
        ${revs.sort((a,b) => b.revision - a.revision).map(e => html`
          <option value="experiment_id:${e.experiment_id}">${e.name} · r${e.revision}</option>`)}
      </optgroup>`)}
    </select></label>
    <label class="field">Scoring &amp; snapshot<select name="group">
      ${groups.map(g => html`<option value="${g.baseline_id}">${configLabel(g)}</option>`)}
    </select></label>
    <label class="field">Baseline<select name="baseline_id">
      ${[...options].reverse().map(r => html`<option value="${r.id}">${r.version} · ${short(r.id)} · ${date(r.created_at)}</option>`)}
    </select></label>
  </section>`;
}

// Break the line at each absent measurement. A real zero sits on the axis.
function chart(html, data, key, width, selected) {
  const mini = width == null;
  const {baseline, runs, total, offset} = data;
  const values = runs.map(run => run[key]).filter(n => n != null);
  const reference = baseline[key];
  if (!values.length) {
    if (mini) return html`<svg aria-hidden="true"></svg>`;
    const field = key === 'tokens' ? 'input_tokens and output_tokens' :
      key === 'cost_usd' ? 'cost_usd' : 'latency_ms';
    return html`<p class="plot-empty">No ${metrics[key].toLowerCase()} measurements in these runs.<br>
      Include ${field} for every prediction to see this trend.</p>`;
  }
  const max = Math.max(...values, reference ?? 0);
  const unit = key === 'errors' || key === 'tokens' ? 1 : 10 ** Math.floor(Math.log10(max / 4 || 1));
  const top = rate(key) ? 1 : Math.max(max, 4 * unit * Math.ceil((max || 1) / (4 * unit)));
  const w = mini ? 140 : Math.max(220, width);
  const h = mini ? 26 : 218;
  const left = mini ? 4 : rate(key) ? 38 : 65, right = mini ? 4 : 9;
  const bottom = mini ? 23 : h - 30, upper = mini ? 3 : 14;
  const stride = (w - left - right) / runs.length;
  const x = i => left + stride * (i + .5);
  const y = n => bottom - n / top * (bottom - upper);
  const index = i => total - offset - runs.length + i + 1;
  const gap = Math.ceil(37 / stride);
  const segments = [];
  runs.forEach((r, i) => {
    if (r[key] == null) return;
    if (!i || runs[i-1][key] == null) segments.push([]);
    segments.at(-1).push([x(i),y(r[key])]);
  });
  const ticks = Array.from({length:5}, (_, i) => top * (i / 4));
  const axis = n => rate(key) ? percent(n) :
    n && n < .01 ? n.toExponential(1) : compact.format(n);
  return html`<svg viewBox="0 0 ${w} ${h}" preserveAspectRatio="none"
      ${mini ? html`aria-hidden="true"` : html`role="group" aria-label="${metrics[key]} by run"`}>
    ${mini ? '' : ticks.map(n => html`
      <line class="axis" x1="${left}" y1="${y(n)}" x2="${w-right}" y2="${y(n)}"/>
      <text x="${left-7}" y="${y(n)+4}" text-anchor="end">${axis(n)}</text>`)}
    ${segments.map(points => html`
      <path class="area" d="M${points[0][0]} ${bottom} L${points.join(' ')} L${points.at(-1)[0]} ${bottom}Z"/>
      <path class="series" d="M${points.join(' ')}"/>`)}
    ${reference == null || mini ? '' : html`<line class="baseline" x1="${left}" x2="${w-right}"
      y1="${y(reference)}" y2="${y(reference)}"/>`}
    ${runs.map((r, i) => {
      const dot = r[key] == null ? html`<text class="missing" text-anchor="middle" x="${x(i)}" y="${bottom-5}">–</text>` :
        html`<circle class="mark" cx="${x(i)}" cy="${y(r[key])}" r="${mini ? 2 : 3.75}"/>`;
      if (mini) return r[key] != null ? dot : '';
      const label = `Run ${index(i)} · ${r.version} · ${format(key, r[key])}`;
      return html`<g class="target" data-point="${i}" tabindex="0" role="button"
          aria-pressed="${i === selected}" aria-label="${label}">
        <title>${label} · ${date(r.created_at)}</title>
        <rect x="${x(i)-stride/2}" y="5" width="${stride}" height="${h-8}" rx="4"/>
        ${dot}${(runs.length-1-i) % gap ? '' :
          html`<text text-anchor="middle" x="${x(i)}" y="${h-9}">#${index(i)}</text>`}
      </g>`;
    })}
  </svg>`;
}

function inspect(html, run, baseline, index) {
  const diff = run.changes;
  return html`<div><div class="row"><strong>#${index} · ${run.version}</strong>
      <a href="${reportLink(run, baseline)}">Open run ↗</a></div>
    <small>${date(run.created_at)} · ${short(run.id)}</small>
    ${run.experiment ? html`<small>${source(run)}</small>` : ''}</div>
    <dl><dt>Passed</dt><dd>${run.passed} / ${run.total}</dd>
      <dt>Scored</dt><dd>${run.scored} / ${run.total}</dd>
      <dt>Agent errors</dt><dd>${run.model_errors}</dd>
      <dt>Judge errors</dt><dd>${run.judge_errors}</dd>
      <dt>Tokens in / out</dt><dd>${run.input_tokens ?? '—'} / ${run.output_tokens ?? '—'}</dd>
    </dl>
    ${diff ? html`<div><small>Changes vs ${baseline.version} · ${short(baseline.id)}</small>
      <div class="tools">
        <a href="${reportLink(run, baseline, 'Improved')}">${diff.improvements} improved</a>
        <a href="${reportLink(run, baseline, 'Regression')}">${diff.regressions} regressed</a>
      </div><small>${diff.excluded} unscored pairs excluded</small></div>` :
      html`<span class="muted">Selected baseline</span>`}`;
}

function comparison(html, data) {
  const {runs, baseline, versions, total, offset} = data;
  const axis = n => 6 + n * 158;
  return html`<section class="panel" aria-label="Run comparison">
    <div class="heading row"><h2>Run comparison</h2><small>Changes vs ${baseline.version} · ${short(baseline.id)}</small></div>
    <div class="scroll"><table class="runs">
      <thead><tr><th>Version</th>${Object.values(metrics).map(name => html`<th>${name}</th>`)}
        <th>Improved</th><th>Regressed</th><th>Excluded</th></tr></thead>
      <tbody>${[...runs].reverse().map((r, i) => html`<tr data-row="${r.id}">
        <td><a class="version" title="${r.version}" href="${reportLink(r, baseline)}">#${total-offset-i} · ${r.version}</a>
          <small title="${date(r.created_at)}">${short(r.id)}${r.id === baseline.id ? ' · Baseline' : ''}</small>
          ${r.experiment ? html`<small class="version" title="${source(r)}">${source(r)}</small>` : ''}</td>
        ${Object.keys(metrics).map(key => html`<td>${format(key, r[key])}
          ${r.delta ? html`<small>${change(html, r, key)}</small>` : ''}</td>`)}
        <td>${r.changes?.improvements ?? '—'}</td><td>${r.changes?.regressions ?? '—'}</td>
        <td>${r.changes?.excluded ?? '—'}</td>
      </tr>`)}</tbody></table></div>
    <p class="note">Pass rate uses all cases. Coverage is the share scored. Changes exclude pairs with an unscored case.
      Tokens combine input and output. A dash means unavailable or not applicable.
      ${[baseline, ...runs].some(r => r.experiment?.kind === 'rescore') ?
        'Re-scores reuse the original run’s latency, tokens and cost.' : ''}</p>
  </section>
  <section class="panel" aria-label="Version stability">
    <div class="heading row"><h2>Version stability</h2><small>Pass rate across matching runs · retries and re-scores excluded</small></div>
    ${versions.length ? html`<div class="scroll"><table>
      <thead><tr><th>Version</th><th>Experiment</th><th>Runs</th><th>Mean</th>
        <th>Range · 0–100%</th><th>Min</th><th>Max</th><th>Spread</th></tr></thead>
      <tbody>${versions.map(v => html`<tr>
        <td><span class="version" title="${v.version}">${v.version}</span></td>
        <td>${v.name ? v.name + ' · r' + v.revision : 'Other runs'}</td>
        <td>${v.count}</td><td>${percent(v.mean)}</td>
        <td><svg class="range" viewBox="0 0 170 18" aria-hidden="true">
          <line class="axis" x1="6" y1="9" x2="164" y2="9"/>
          <line class="interval" x1="${axis(v.min)}" y1="9" x2="${axis(v.max)}" y2="9"/>
          <circle cx="${axis(v.mean)}" cy="9" r="5"/>
        </svg></td>
        <td>${percent(v.min)}</td><td>${percent(v.max)}</td>
        <td>${format('pass_rate', v.spread, true)}</td>
      </tr>`)}</tbody></table></div>` : ''}
    <p class="note">${versions.some(v => v.count > 1) ?
      'The dot marks the mean. Spread is the maximum minus the minimum in percentage points (pp).' :
      document.documentElement.hasAttribute('data-demo') ? 'One run per version in this sample.' :
      html`Repeat a version in <a href="#experiments">Experiments</a> to measure the spread in pass rate.`}</p>
  </section>`;
}

function download(data, raw) {
  const blob = new Blob([raw], {type:'application/json'});
  const link = document.createElement('a');
  link.href = URL.createObjectURL(blob);
  link.download = `analytics-${short(data.baseline.id)}.json`;
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 1000);
}

export async function mount(root, {api, html, go, params, signal}) {
  const query = new URLSearchParams();
  for (const key of ['dataset_id','experiment_id','series_id','baseline_id','offset']) {
    if (params.get(key)) query.set(key, params.get(key));
  }
  const find = selector => root.querySelector(selector);
  let data, raw;
  try {
    raw = await api('analytics?' + query, {raw:true});
    data = JSON.parse(raw);
  } catch (error) {
    if (![404,422].includes(error.status)) throw error;
    root.innerHTML = html`<div class="title-row"><h1>Analytics</h1></div>
      <section class="panel empty" role="alert"><h2>Comparison unavailable</h2>
      <p>${error.message}</p><a class="btn" href="#analytics">Clear filters</a></section>`;
    return;
  }
  if (signal.aborted) return;
  const {baseline, runs, offset, total, limit, dataset_id, series_id, experiment_id} = data;
  if (!runs.length) {
    root.innerHTML = html`<div class="title-row"><h1>Analytics</h1></div><section class="panel empty">
      <h2>${query.size ? 'No completed runs match these filters' : 'Compare your first two runs'}</h2>
      <p>Run demo-v1 and demo-v2 on Vacancy search with dataset checks.<br>
        Then compare pass rate, latency and case changes here.</p>
      <a class="btn primary" href="#jobs">Start a job</a>
      ${query.size ? html`<a class="btn" href="#analytics">Clear filters</a>` : html`<a class="btn" href="./#runs">Open demo</a>`}
    </section>`;
    return;
  }

  let selected = runs.length - 1;
  if (selected > 0 && runs[selected].id === baseline.id) selected--;
  let metric = 'pass_rate';
  const position = i => total - offset - runs.length + i + 1;
  root.innerHTML = html`<div class="title-row"><h1>Analytics</h1><div class="tools">
    <button class="btn" data-refresh>Refresh</button>
    <button class="btn primary" data-export>Export page JSON</button></div></div>
    <div class="analytics stack">
      ${controls(html, data)}
      ${data.pending ? html`<p class="muted">${data.pending} older runs still need indexing. Refresh to index the next 10.</p>` : ''}
      <section class="panel padded stack" aria-label="Run trends">
        <div class="row"><h2>Run trends</h2><div class="tools">
          ${total > limit ? html`<button class="btn" data-older>Older</button>` : ''}
          <small>${total === 1 ? '1 compatible run' : `${position(0)}–${total-offset} of ${total} compatible runs`}</small>
          ${total > limit ? html`<button class="btn" data-newer>Newer</button>` : ''}
        </div></div>
        <div class="metric-tabs" role="group" aria-label="Plot metric">
          ${Object.entries(metrics).map(([key,title]) => html`<button type="button" data-metric="${key}"
            aria-label="${title}" aria-pressed="${key === metric}">
            <span class="muted">${title}</span><strong></strong><span data-delta></span>
            ${chart(html, data, key)}</button>`)}
        </div>
        <div class="plot-layout">
          <div class="stack">
            <div class="row"><div class="legend"></div>
              <select aria-label="Inspect run" name="inspect">
                ${runs.map((r,i) => html`<option value="${i}">#${position(i)} · ${r.version} · ${short(r.id)}</option>`)}
              </select>
            </div>
            <div class="plot"></div>
          </div>
          <div class="inspect stack" aria-live="polite"></div>
        </div>
        ${total === 1 ? html`<p class="muted">Only one compatible run. <a href="#jobs">Run another version</a>
          on the same dataset with the same evaluator to see changes.</p>` : ''}
      </section>
      ${comparison(html, data)}
    </div>`;

  const filter = experiment_id ? {experiment_id} : series_id ? {series_id} : {};
  const view = {dataset_id, ...filter, baseline_id:baseline.id, offset};
  function onSelect(name, initial, action) {
    const field = find(`select[name=${name}]`);
    field.value = initial;
    field.onchange = () => action(field.value);
  }
  const hasRevision = (dataset, key, id) => data.experiments.some(e => e.dataset_id === dataset && e[key] === id);
  const scope = Object.entries(filter)[0] || [];
  onSelect('dataset_id', dataset_id, id => {
    const keep = hasRevision(id, ...scope) ? filter : {};
    go('analytics', {dataset_id:id, ...keep});
  });
  onSelect('experiment', scope.join(':'), value => {
    const [key,id] = value.split(':');
    const keep = !id || hasRevision(dataset_id, key, id) ? {dataset_id} : {};
    go('analytics', id ? {...keep, [key]:id} : keep);
  });
  onSelect('group', data.groups.find(g => g.active).baseline_id,
    baseline_id => go('analytics', {dataset_id, ...filter, baseline_id}));
  onSelect('baseline_id', baseline.id, baseline_id => go('analytics', {...view, baseline_id}));
  find('[data-export]').onclick = () => download(data, raw);
  find('[data-refresh]').onclick = () => go('analytics', view);
  if (total > limit) {
    find('[data-older]').disabled = offset + limit >= total;
    find('[data-newer]').disabled = offset === 0;
    find('[data-older]').onclick = () => go('analytics', {...view, offset:offset+limit});
    find('[data-newer]').onclick = () => go('analytics', {...view, offset:Math.max(0,offset-limit)});
  }

  const plot = find('.plot');
  const tabs = root.querySelectorAll('[data-metric]');
  function select(index) {
    selected = index;
    const run = runs[index];
    find('[name=inspect]').value = index;
    for (const tab of tabs) {
      const key = tab.dataset.metric;
      tab.querySelector('strong').textContent = format(key, run[key]);
      tab.querySelector('[data-delta]').innerHTML = change(html, run, key);
    }
    for (const node of plot.querySelectorAll('[data-point]')) {
      node.setAttribute('aria-pressed', Number(node.dataset.point) === index);
    }
    for (const row of root.querySelectorAll('[data-row]')) {
      row.setAttribute('aria-current', row.dataset.row === run.id);
    }
    find('.inspect').innerHTML = inspect(html, run, baseline, position(index));
  }
  function draw() {
    plot.innerHTML = chart(html, data, metric, plot.clientWidth, selected);
    find('.legend').innerHTML = html`<span>${metrics[metric]}</span>
      <span class="prior">Baseline ${format(metric, baseline[metric])}</span>`;
  }
  for (const tab of tabs) {
    tab.onclick = () => {
      metric = tab.dataset.metric;
      for (const other of tabs) other.setAttribute('aria-pressed', other === tab);
      draw();
    };
  }
  plot.onclick = event => {
    const target = event.target.closest('[data-point]');
    if (target) select(Number(target.dataset.point));
  };
  plot.onkeydown = event => {
    if (!['Enter',' ','ArrowLeft','ArrowRight'].includes(event.key)) return;
    event.preventDefault();
    const shift = event.key === 'ArrowLeft' ? -1 : event.key === 'ArrowRight' ? 1 : 0;
    const index = Number(event.target.dataset.point) + shift;
    if (!runs[index]) return;
    select(index);
    plot.querySelector(`[data-point="${index}"]`).focus();
  };
  onSelect('inspect', selected, value => select(Number(value)));
  select(selected);
  let width;
  const observer = new ResizeObserver(() => {
    if (plot.clientWidth === width) return;
    width = plot.clientWidth;
    draw();
  });
  observer.observe(plot);
  signal.addEventListener('abort', () => observer.disconnect(), {once:true});
}
