import {percent, rateFromPercent} from './ui.mjs';

const active = ['queued', 'running', 'cancelling', 'finishing'];
const resumable = ['cancelled', 'failed', 'interrupted'];
const pageSize = 12;
const date = value => new Date(value).toLocaleString();

export async function mount(root, {api, html, notify, go, params, signal, config}) {
  const id = params.get('id');
  if (id && !/^[a-zA-Z0-9][a-zA-Z0-9._-]{0,95}$/.test(id)) throw Error('Invalid job ID.');
  const [datasets, initialRuns, rules] = await Promise.all([
    api('datasets'), api('runs'), api('evaluators')
  ]);
  const evaluators = rules.filter(rule => rule.available);
  const find = selector => root.querySelector(selector);
  const dataset = key => datasets.find(d => d.id === key)?.name || key;
  let runs = initialRuns;
  let offset = 0, timer, generation = 0, acting = false;
  const badge = j => html`<span class="badge ${j.errors || j.status === 'failed' ? 'red' :
    j.status === 'completed' ? 'green' : ''}">${j.status}</span>`;

  root.innerHTML = html`<div class="title-row"><h1>Runs &amp; jobs</h1>
    <a class="btn" href="./#runs">All runs ↗</a></div>
    <div class="stack">
      <div class="grid">
        <section class="panel padded stack" aria-label="New job">
          <h2>New job</h2>
          <form>
            <label class="field">Dataset
              <select name="dataset_id" required>${datasets.map(d => html`
                <option value="${d.id}">${d.name} · ${d.count} cases</option>`)}</select>
            </label>
            <div class="split">
              <label>Runner<select name="runner" required></select></label>
              <label>Version<input name="version" maxlength="100" required></label>
            </div>
            <p class="error" id="runner-warning"></p>
            <div class="split">
              <label>Minimum pass rate (%)<input name="threshold" type="number" min="0"
                max="100" step="any" value="100" required></label>
              <label>Parallel cases (1–8)<input name="concurrency" type="number"
                min="1" max="8" value="2" required></label>
            </div>
            <label class="field">Evaluator
              <select name="evaluator_id">
                <option value="">Dataset checks</option>
                ${evaluators.map(rule => html`<option value="${rule.id}">${rule.name} · v${rule.version}</option>`)}
              </select>
            </label>
            <label><input type="checkbox" name="judge"> Ollama judge
              <span class="muted">${config.judge_model || '· Set OLLAMA_MODEL to enable'}</span>
            </label>
            <label class="field">Baseline<select name="baseline_id"></select></label>
            <p class="error" role="alert"></p>
            <div class="row"><button class="btn primary" type="submit">Start job</button>
              <a id="open-dataset">View dataset ↗</a></div>
          </form>
        </section>
        <section class="panel padded stack" aria-label="Job details">
          <div class="row"><h2>Job details</h2>
            <button type="button" class="btn" id="refresh">Refresh</button></div>
          <div id="job" class="stack"></div>
          <p class="error" role="alert" id="job-error"></p>
        </section>
      </div>
      <section class="panel" aria-label="Job history">
        <div class="heading row"><h2>Job history</h2>
          <small>Jobs run in order. You can leave this page.</small></div>
        <div class="scroll" id="jobs"></div>
        <div class="pagination"><button class="btn" id="prev">Previous</button>
          <span id="range"></span><button class="btn" id="next">Next</button></div>
      </section>
    </div>`;
  const form = find('form');
  const controls = form.elements;
  const start = find('[type=submit]');
  const preselected = params.get('evaluator_id');
  if (preselected) {
    if (evaluators.some(rule => rule.id === preselected)) controls.evaluator_id.value = preselected;
    else {
      controls.evaluator_id.prepend(new Option('Unavailable · choose a rule', 'missing', true, true));
      controls.evaluator_id.value = 'missing';
      find('form [role=alert]').textContent = 'Requested evaluator unavailable. Select another evaluator.';
    }
  }
  const agents = config.runners;
  function baselines() {
    const select = controls.baseline_id, previous = select.value;
    const evaluator = controls.evaluator_id.value;
    controls.judge.disabled = !config.judge_model || !!evaluator;
    if (controls.judge.disabled) controls.judge.checked = false;
    const judge = controls.judge.checked ? config.judge_model : null;
    const compatible = runs.filter(r => r.dataset_id === controls.dataset_id.value &&
      (r.evaluator_id ?? '') === evaluator && (evaluator || r.judge_model === judge));
    select.innerHTML = html`<option value="">No baseline</option>${compatible.map(r =>
      html`<option value="${r.id}">${r.version} · ${percent(r.pass_rate)} · ${date(r.created_at)} · ${r.id.slice(0,8)}</option>`)}`;
    if (compatible.some(r => r.id === previous)) select.value = previous;
  }
  function version() {
    controls.version.value = agents.find(a => a.name === controls.runner.value)?.version || '';
  }
  function configure() {
    const available = agents.filter(a => a.kind !== 'demo' || controls.dataset_id.value === 'demo');
    controls.runner.innerHTML = html`${available.map(a =>
      html`<option value="${a.name}">${a.name} · ${a.kind}</option>`)}`;
    start.disabled = !available.length || controls.evaluator_id.value === 'missing';
    find('#runner-warning').textContent = config.runner_error || (available.length ? '' :
      'No compatible runner. Configure an HTTP agent in EVAL_RUNNERS_FILE or choose the demo dataset.');
    find('#open-dataset').href = './#datasets/' + controls.dataset_id.value;
    version();
    baselines();
  }
  controls.dataset_id.onchange = configure;
  controls.runner.onchange = version;
  controls.judge.onchange = baselines;
  controls.evaluator_id.onchange = () => {
    baselines();
    const missing = controls.evaluator_id.value === 'missing';
    find('form [role=alert]').textContent = missing ? 'Choose an available evaluator.' : '';
    start.disabled = missing || !controls.runner.value;
  };
  configure();

  function details(j) {
    if (!j) return html`<p class="muted">Start a job to follow progress here. The demo runners work locally on Vacancy search.</p>
      <p>Each completed case is saved. You can resume stopped jobs and retry agent or judge errors separately.</p>`;
    const issues = Object.entries(j.issues);
    return html`<div class="row"><strong>${j.version}</strong>${badge(j)}</div>
      <div><a href="./#datasets/${j.dataset_id}">${dataset(j.dataset_id)}</a>
        <p class="muted">${j.runner} · ${j.concurrency} parallel · ${percent(j.min_pass)} minimum</p>
        <p class="muted">${j.evaluator_name ? j.evaluator_name + ' · v' + j.evaluator_version : j.judge_model || 'Dataset checks'} · ${j.baseline_id ?
          html`<a href="./#runs/${j.baseline_id}">View baseline ↗</a>` : 'No baseline'}</p>
      </div>
      <div class="row" role="status"><progress aria-label="Cases completed" max="${j.total}"
        value="${j.completed}"></progress><span>${j.completed} / ${j.total} cases</span>
        <span class="${j.errors ? 'error' : 'muted'}">${j.errors} ${j.errors === 1 ? 'error' : 'errors'}</span>
      </div>
      <div><small>Updated ${date(j.updated_at)}</small><p class="mono">${j.id}</p>
        ${j.retry_of ? html`<a href="#jobs?id=${j.retry_of}">Original job ↗</a>` : ''}</div>
      ${j.message ? html`<p class="error">${j.message}</p>` : ''}
      ${issues.length ? html`<div>${issues.map(([key, text]) =>
        html`<p><code>${key}</code> · ${text}</p>`)}
        ${j.errors > issues.length ? html`<small>Showing the first ${issues.length} errors.</small>` : ''}</div>` : ''}
      ${j.status === 'cancelling' ? html`<p>Waiting for in-flight calls to finish.</p>` : ''}
      ${resumable.includes(j.status) ? html`<p>Resume uses saved results. Calls interrupted before saving may run again.</p>` : ''}
      ${j.run_id && j.errors ? html`<p>Retry creates a new run. Only agent or judge errors are retried.</p>` : ''}
      <div class="tools">
        ${j.run_id ? html`<a class="btn primary" href="./#runs/${j.run_id}">Open run ↗</a>` : ''}
        ${j.run_id && j.errors ? html`<button class="btn" data-action="retry">Retry errors</button>` : ''}
        ${resumable.includes(j.status) ? html`<button class="btn primary" data-action="resume">Resume job</button>` : ''}
        ${['queued','running'].includes(j.status) ? html`<button class="btn" data-action="cancel">Cancel job</button>` : ''}
      </div>`;
  }

  function history(rows, selected) {
    if (!rows.length) return html`<p class="note">No jobs yet. Your first job will appear here.</p>`;
    return html`<table><thead><tr><th>Version</th><th>Runner</th><th>Status</th>
      <th>Cases</th><th>Errors</th><th>Created</th><th>Report</th></tr></thead>
      <tbody>${rows.map(j => html`<tr>
        <td><a href="#jobs?id=${j.id}" aria-current="${j.id === selected ? 'true' : 'false'}">${j.version} · ${j.id.slice(0,8)}</a></td>
        <td>${j.runner}</td><td>${badge(j)}</td><td>${j.completed} / ${j.total}</td>
        <td>${j.errors}</td><td>${date(j.created_at)}</td>
        <td>${j.run_id ? html`<a href="./#runs/${j.run_id}">Run ↗</a>` : '—'}</td>
      </tr>`)}</tbody></table>`;
  }

  async function refresh() {
    if (acting || signal.aborted) return;
    clearTimeout(timer);
    const ticket = ++generation;
    try {
      const rows = await api(`jobs?offset=${offset}&limit=${pageSize + 1}`);
      const key = id || rows[0]?.id;
      const job = key ? await api('jobs/' + key) : null;
      const latest = [...rows, job].some(j => j?.run_id && !runs.some(r => r.id === j.run_id)) ? await api('runs') : null;
      if (ticket !== generation || signal.aborted) return;
      if (latest) { runs = latest; baselines(); }
      find('#job-error').textContent = '';
      find('#job').innerHTML = details(job);
      const visible = rows.slice(0, pageSize);
      find('#jobs').innerHTML = history(visible, key);
      find('#range').textContent = visible.length ? `${offset+1}–${offset+visible.length}` : '0';
      find('#prev').disabled = offset === 0;
      find('#next').disabled = rows.length <= pageSize;
      const action = find('[data-action]');
      if (action) action.onclick = () => mutate('jobs/' + key + '/' + action.dataset.action, action);
      if ([...visible, job].some(j => active.includes(j?.status))) timer = setTimeout(refresh, 900);
    } catch (error) {
      if (ticket !== generation || signal.aborted) return;
      find('#job-error').textContent = error.message;
      if (error.status === 404 && id) find('#job').innerHTML = html`<a href="#jobs">Show latest jobs</a>`;
      if (!error.status || error.status >= 500) timer = setTimeout(refresh, 4000);
    }
  }

  async function mutate(path, button, body) {
    if (acting) return;
    acting = true;
    ++generation;
    clearTimeout(timer);
    button.disabled = true;
    const errorBox = body ? find('form .error[role=alert]') : find('#job-error');
    errorBox.textContent = '';
    try {
      const job = await api(path, {method:'POST', body});
      if (signal.aborted) return;
      notify(job.status === 'queued' ? 'Job queued' : 'Cancellation requested');
      go('jobs', {id:job.id});
    } catch (error) {
      errorBox.textContent = error.message;
      button.disabled = false;
      acting = false;
      if (!signal.aborted) timer = setTimeout(refresh, 4000);
    }
  }
  form.onsubmit = event => {
    event.preventDefault();
    if (start.disabled) return;
    mutate('jobs', start, {
      dataset_id:controls.dataset_id.value, runner:controls.runner.value,
      version:controls.version.value.trim(), min_pass:rateFromPercent(controls.threshold.value),
      concurrency:Number(controls.concurrency.value), baseline_id:controls.baseline_id.value || null,
      judge:controls.judge.checked, evaluator_id:controls.evaluator_id.value || null
    });
  };
  find('#refresh').onclick = refresh;
  find('#prev').onclick = () => { offset = Math.max(0, offset - pageSize); refresh(); };
  find('#next').onclick = () => { offset += pageSize; refresh(); };
  signal.addEventListener('abort', () => clearTimeout(timer), {once:true});
  await refresh();
}
