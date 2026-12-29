import {percent, rateFromPercent} from './ui.mjs';
import {downloadReport} from './access.mjs';

const date = value => new Date(value).toLocaleString();
const short = key => key.slice(0,8);
const title = rule => rule ? rule.name + ' · v' + rule.version : 'Dataset checks';
const active = ['queued','running','cancelling','finishing'];
const pageSize = 5;
function asPercent(rate) {
  const [mantissa, power = '0'] = String(rate).split('e');
  return Number(mantissa + 'e' + (Number(power) + 2));
}

function editor(root, {api,html,go,notify,signal,config}, datasets, rules, source, back) {
  const previous = source?.id;
  root.innerHTML = html`<div class="title-row"><h1>Experiments</h1>
    ${back ? html`<a href="#experiments?id=${back}">Back to snapshot</a>` : ''}</div>
    <form>
      <div class="grid">
        <section class="panel padded stack" aria-label="Experiment settings">
          <h2>${previous ? 'New revision' : 'New experiment'}</h2>
          <label class="field">Experiment name<input name="name" required maxlength="100"
            placeholder="Search quality" value="${source?.name}"></label>
          <label class="field">Dataset<select name="dataset_id" required>${datasets.map(d =>
            html`<option value="${d.id}">${d.name} · ${d.count} cases</option>`)}</select></label>
          <label class="field">Runner<select name="runner" required></select></label>
          <p class="error" id="runner-warning"></p>
          <label class="field">Report version<input name="version" required maxlength="100"></label>
          <div class="split">
            <label>Minimum pass rate (%)<input type="number" step="any" min="0" max="100"
              name="threshold" required value="${asPercent(source?.min_pass ?? 1)}"></label>
            <label>Parallel cases (1–8)<input type="number" min="1" max="8" required
              name="concurrency" value="${source?.concurrency ?? 2}"></label>
          </div>
          <label class="field">Evaluator<select name="evaluator_id" required>
            <option value="dataset">Dataset checks</option>
            ${rules.map(r => html`<option value="${r.id}">${title(r)}</option>`)}
          </select></label>
          <a href="#evaluators">Manage evaluators ↗</a>
        </section>
        <section class="panel padded stack" aria-label="Deployment notes">
          <div class="row"><h2>Deployment notes</h2><span class="badge">Optional</span></div>
          <p class="muted">These fields document the deployed agent. They stay in the snapshot
            and are never sent to the runner. Change the deployed agent to test a new prompt or model.</p>
          <div class="split">
            <label>Model<input name="model" maxlength="100" value="${source?.model}"></label>
            <label>Prompt revision<input name="prompt_revision" maxlength="100"
              value="${source?.prompt_revision}"></label>
          </div>
          <label class="field">Prompt text<textarea name="prompt" rows="8" maxlength="32000"></textarea></label>
          <small>Prompt text is saved and included in JSON exports. Leave out credentials.</small>
          <p>Saving creates an immutable snapshot. Start runs separately from its detail page.</p>
          <p class="error" role="alert"></p>
          <div class="tools"><button class="btn primary" type="submit">${previous ?
            'Save revision ' + (source.revision + 1) : 'Save experiment'}</button>
            ${back ? html`<a class="btn" href="#experiments?id=${back}">Cancel</a>` : ''}
          </div>
        </section>
      </div>
    </form>`;
  const form = root.querySelector('form'), c = form.elements;
  const save = form.querySelector('button'), error = form.querySelector('[role=alert]');
  c.namedItem('name').readOnly = !!previous;
  c.prompt.value = source?.prompt || '';
  if (source) {
    c.dataset_id.value = source.dataset_id;
    c.evaluator_id.value = source.evaluator_id || 'dataset';
    if (c.evaluator_id.selectedIndex < 0) {
      error.textContent = 'Previous evaluator unavailable. Select another evaluator or dataset checks.';
    }
  }
  let saving = false;
  function configure(preferred) {
    const choices = config.runners.filter(r => r.kind !== 'demo' || c.dataset_id.value === 'demo');
    c.runner.innerHTML = html`${choices.map(r => html`<option value="${r.name}">${r.name} · ${r.version} · ${r.kind}</option>`)}`;
    if (preferred) c.runner.value = preferred;
    c.runner.onchange = () => {
      const current = choices.find(r => r.name === c.runner.value);
      save.disabled = !current || saving;
      c.version.value = current?.version || '';
      form.querySelector('#runner-warning').textContent = config.runner_error || (current ? '' :
        choices.length ? 'Previous runner unavailable. Choose another runner.' :
          'No compatible runner. Choose Vacancy search or configure an HTTP runner on the server.');
    };
    c.runner.onchange();
  }
  c.dataset_id.onchange = () => configure(c.runner.value);
  configure(source?.runner);
  if (source && c.runner.value && source.version !== source.runner_version) c.version.value = source.version;
  form.onsubmit = async event => {
    event.preventDefault();
    if (saving || save.disabled) return;
    saving = save.disabled = true;
    error.textContent = '';
    try {
      const body = {
        name:c.namedItem('name').value.trim(), previous_id:previous || null,
        version:c.version.value.trim(), runner:c.runner.value, dataset_id:c.dataset_id.value,
        min_pass:rateFromPercent(c.threshold.value), concurrency:Number(c.concurrency.value),
        evaluator_id:c.evaluator_id.value === 'dataset' ? null : c.evaluator_id.value,
        model:c.model.value.trim() || null, prompt_revision:c.prompt_revision.value.trim() || null,
        prompt:c.prompt.value || null
      };
      const saved = await api('experiments',{body});
      if (signal.aborted) return;
      notify('Revision ' + saved.revision + ' saved');
      go('experiments',{id:saved.id});
    } catch (issue) {
      error.textContent = issue.message;
      saving = false;
      save.disabled = !c.runner.value;
    }
  };
}

export async function mount(root, ctx) {
  const {api,html,notify,signal,go,params,config} = ctx;
  const [versions,allRules] = await Promise.all([api('experiments'),api('evaluators')]);
  const rules = allRules.filter(r => r.available);
  const id = params.get('id') || versions[0]?.id;
  if (id && !versions.some(v => v.id === id)) {
    root.innerHTML = html`<div class="title-row"><h1>Experiments</h1></div>
      <section class="panel padded stack"><p role="alert">Experiment revision not found.</p>
      <a href="#experiments">View experiments</a></section>`;
    return;
  }
  const path = 'experiments/' + id;
  const snapshot = id && !params.has('new') ? await api(path) : null;
  if (!snapshot || params.has('edit')) {
    return editor(root,ctx,await api('datasets'),rules,snapshot,id);
  }
  const s = snapshot, find = selector => root.querySelector(selector);
  const family = versions.filter(v => v.series_id === s.series_id).sort((a,b) => b.revision-a.revision);
  const latest = family[0];
  const series = new Map();
  for (const v of versions) {
    if (!series.has(v.series_id) || series.get(v.series_id).revision < v.revision) series.set(v.series_id,v);
  }
  const runner = config.runners.find(r => r.name === s.runner);
  const issue = runner?.version !== s.runner_version || runner?.kind !== s.runner_kind ?
    'Runner unavailable or changed. Save a new revision to use the current runner.' :
    s.evaluator_id && !rules.some(r => r.id === s.evaluator_id) ?
      'Evaluator unavailable. Save a new revision to use a different evaluator.' : '';
  root.innerHTML = html`<div class="title-row"><h1>Experiments</h1>
    <a class="btn" href="#experiments?new=1">New experiment</a></div>
    <div class="stack">
      <section class="panel padded grid" aria-label="Choose snapshot">
        <label class="field">Experiment<select id="experiment">${[...series.values()].map(v =>
          html`<option value="${v.id}">${v.name}</option>`)}</select></label>
        <label class="field">Revision<select id="revision">${family.map(v =>
          html`<option value="${v.id}">Revision ${v.revision} · ${date(v.created_at)}</option>`)}</select></label>
      </section>
      <div class="grid">
        <section class="panel padded stack" aria-label="Snapshot">
          <div class="row"><h2>Snapshot</h2><span class="badge">Revision ${s.revision}</span></div>
          <div><strong>${s.runner} · ${s.runner_version}</strong>
            <p class="muted">${s.runner_kind} runner · Report version ${s.version}</p></div>
          <div><a href="./#datasets/${s.dataset_id}">${s.dataset_name} ↗</a> · ${s.total} cases
            <p>${title(s.evaluator)} · ${percent(s.min_pass)} minimum</p></div>
          <details><summary>Dataset fingerprint · ${short(s.dataset_hash)}</summary>
            <code>${s.dataset_hash}</code></details>
          ${s.model || s.prompt_revision || s.prompt ? html`<details>
            <summary>Deployment notes · ${s.model || s.prompt_revision || 'Prompt'}</summary>
            <small>Stored with this revision. These notes do not change the runner.</small>
            <p>Model · ${s.model || '—'}</p><p>Prompt revision · ${s.prompt_revision || '—'}</p>
            ${s.prompt ? html`<pre>${s.prompt}</pre><small>Prompt SHA-256</small>
              <p class="mono">${s.prompt_hash}</p>` : ''}
          </details>` : ''}
          <div class="tools">
            ${latest.id === id ? html`<a class="btn" href="#experiments?id=${id}&amp;edit=1">New revision</a>` :
              html`<a class="btn" href="#experiments?id=${latest.id}">Latest revision</a>`}
            <a class="btn" href="./api/${path}/export" data-download download>Export JSON</a>
          </div>
        </section>
        <section class="panel padded stack" aria-label="Launch">
          <h2>Run revision ${s.revision}</h2>
          <form id="launch">
            <label>Repetitions (1–10)<input name="repetitions" type="number" min="1" max="10" value="1" required></label>
            <output class="muted" aria-live="polite"></output>
            <p>Jobs run in order with up to ${s.concurrency} cases in parallel. Each repetition calls the agent again.</p>
            ${config.langfuse ? html`<p>Completed jobs export traces to the configured Langfuse instance.</p>` : ''}
            <p class="error" role="alert">${issue}</p>
            <div class="tools"><button class="btn primary" type="submit">Launch</button>
              <a href="#analytics?experiment_id=${id}">View analytics ↗</a></div>
          </form>
        </section>
      </div>
      <section class="panel" aria-label="Run history">
        <div class="heading row"><h2>Run history</h2><button class="btn" id="refresh">Refresh</button></div>
        <p class="error" role="alert" id="history-error"></p>
        <div id="batches"></div>
        <div class="pagination" hidden><button class="btn" id="prev">Previous</button>
          <span id="page"></span><button class="btn" id="next">Next</button></div>
      </section>
    </div>
    <dialog aria-labelledby="rescore-title"></dialog>`;

  find('#experiment').value = latest.id;
  find('[data-download]').onclick = event => {
    event.preventDefault();
    downloadReport(path + '/export', 'experiment-' + id + '.json').catch(e => notify(e.message));
  };
  find('#revision').value = id;
  for (const select of root.querySelectorAll('select')) {
    select.onchange = () => go('experiments',{id:select.value});
  }
  const form = find('#launch'), count = form.elements.repetitions, launch = find('#launch button');
  const dialog = find('dialog'), history = find('#batches');
  launch.disabled = !!issue;
  count.oninput = () => {
    find('output').textContent = count.validity.valid ?
      count.value + ' × ' + s.total + ' cases · ' + (count.value*s.total) + ' planned agent calls' : '';
  };
  count.oninput();

  function row(item) {
    const r = item.summary;
    const bad = ['failed','interrupted'].includes(item.status) || r?.errors;
    return html`<div class="row">
      <div class="tools"><span class="muted">#${item.ordinal}</span>
        ${item.job_id ? html`<a href="#jobs?id=${item.job_id}">Job ${short(item.job_id)}</a>` : ''}
        <span class="badge ${bad ? 'red' : item.status === 'completed' ? 'green' : ''}">${item.status}</span>
        ${r ? html`<strong>${r.passed}/${r.total} · ${percent(r.pass_rate)}</strong>
          <span class="badge ${r.gate_passed ? 'green' : 'red'}">${r.gate_passed ? 'Pass' : 'Fail'}</span>
          ${r.errors ? html`<span class="error">${r.errors} errors</span>` : ''}
          <small>${r.evaluator_id ? r.evaluator_name + ' · v' + r.evaluator_version : 'Dataset checks'}</small>` :
          html`<small>${item.completed} / ${s.total} cases</small>`}
      </div>
      ${r ? html`<div class="tools">
        <a href="./#runs/${r.id}">Run ${short(r.id)} ↗</a>
        <button class="btn" data-rescore="${r.id}">Re-score</button></div>` : ''}
    </div>`;
  }
  function batch(b) {
    return html`<article class="case stack">
      <div class="row"><div class="tools">
        ${b.source_run_id ? html`<strong>${b.kind === 'retry' ? 'Retry' : 'Re-score'}</strong>
          <a href="./#runs/${b.source_run_id}">Source ${short(b.source_run_id)} ↗</a>` :
          html`<strong>Batch ${short(b.id)}</strong>`}
        <small>${date(b.created_at)}</small>
      </div>
      ${!b.source_run_id && !issue ? html`<button class="btn" data-repeat="${b.items.length}">Repeat batch</button>` : ''}
      </div>
      ${b.items.map(row)}
    </article>`;
  }

  let offset = 0, generation = 0, timer, visible = [];
  async function refresh() {
    clearTimeout(timer);
    const ticket = ++generation;
    try {
      const batches = await api(path + '/history?offset=' + offset + '&limit=' + (pageSize+1));
      if (ticket !== generation || signal.aborted) return;
      visible = batches.slice(0,pageSize);
      history.innerHTML = visible.length ? html`${visible.map(batch)}` :
        html`<p class="note">Launch this revision to see jobs and completed reports here.</p>`;
      find('#history-error').textContent = '';
      find('.pagination').hidden = !offset && batches.length <= pageSize;
      find('#prev').disabled = offset === 0;
      find('#next').disabled = batches.length <= pageSize;
      find('#page').textContent = 'Page ' + (offset/pageSize+1);
      if (visible.some(b => b.items.some(i => active.includes(i.status)))) timer = setTimeout(refresh,1000);
    } catch (error) {
      if (signal.aborted || ticket !== generation) return;
      find('#history-error').textContent = error.message;
      if (!error.status || error.status >= 500) timer = setTimeout(refresh,4000);
    }
  }
  find('#refresh').onclick = refresh;
  find('#prev').onclick = () => { offset = Math.max(0,offset-pageSize); refresh(); };
  find('#next').onclick = () => { offset += pageSize; refresh(); };
  signal.addEventListener('abort', () => clearTimeout(timer), {once:true});

  form.onsubmit = async event => {
    event.preventDefault();
    if (launch.disabled) return;
    launch.disabled = true;
    form.querySelector('[role=alert]').textContent = '';
    try {
      const result = await api(path+'/launch',{body:{repetitions:Number(count.value)}});
      if (signal.aborted) return;
      notify('Queued ' + result.items.length + (result.items.length === 1 ? ' job' : ' jobs'));
      offset = 0;
      await refresh();
    } catch (error) {
      form.querySelector('[role=alert]').textContent = error.message;
    } finally { launch.disabled = false; }
  };

  function rescore(run) {
    const options = rules.filter(r => r.id !== run.evaluator_id);
    if (run.evaluator_id && !s.requires_evaluator) options.push(null);
    dialog.innerHTML = html`<form>
      <h2 id="rescore-title">Re-score run ${short(run.id)}</h2>
      <p>Reuse saved answers and tool calls without calling the agent. Timing, cost and token counts
        come from the original run. An Ollama evaluator will call its configured model.</p>
      ${options.length ? html`<label>New evaluator<select name="evaluator_id">${options.map(r =>
        html`<option value="${r?.id}">${title(r)}</option>`)}</select></label>` :
        html`<p><a href="#evaluators">Create a different evaluator</a> to re-score these answers.</p>`}
      <p class="error" role="alert"></p>
      <div class="tools">${options.length ? html`<button class="btn primary" type="submit">Save re-score</button>` : ''}
        <button class="btn" type="button">Cancel</button></div>
    </form>`;
    const submit = dialog.querySelector('[type=submit]'), cancel = dialog.querySelector('[type=button]');
    cancel.onclick = () => dialog.close();
    dialog.oncancel = event => { if (cancel.disabled) event.preventDefault(); };
    dialog.querySelector('form').onsubmit = async event => {
      event.preventDefault();
      if (!submit || submit.disabled) return;
      submit.disabled = cancel.disabled = true;
      submit.textContent = 'Scoring…';
      dialog.querySelector('[role=alert]').textContent = '';
      try {
        const body = {run_id:run.id, evaluator_id:dialog.querySelector('select').value || null};
        await api(path + '/rescore',{body});
        if (signal.aborted) return;
        dialog.close();
        notify('New report saved');
        offset = 0;
        await refresh();
      } catch (error) {
        dialog.querySelector('[role=alert]').textContent = error.message;
        submit.disabled = cancel.disabled = false;
        submit.textContent = 'Save re-score';
      }
    };
    dialog.showModal();
  }
  history.onclick = event => {
    const button = event.target.closest('button');
    if (!button) return;
    if (button.dataset.repeat) {
      count.value = button.dataset.repeat;
      count.oninput();
      count.focus();
      notify('Repetitions copied. Select Launch to start a new batch.');
    } else {
      const item = visible.flatMap(b => b.items).find(i => i.run_id === button.dataset.rescore);
      if (item?.summary) rescore(item.summary);
    }
  };
  await refresh();
}
