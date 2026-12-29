import {percent, rateFromPercent, readResponse} from './ui.mjs';

const rules = {exact:'Exact match', contains:'Contains reference', keywords:'Keyword coverage'};
const hints = {
  exact:'Compare the full answer with the reference. JSON object key order is ignored.',
  contains:'Pass if the answer contains the reference as a substring.',
  keywords:'Score the share of listed words or phrases found anywhere in the answer.'
};
const metricId = metric => metric.name + '@' + metric.version;
const preset = 'Pass if the answer states all required facts and makes no unsupported claims. Allow paraphrases.';

function describe(config) {
  if (config.kind === 'ollama') return 'Ollama · ' + config.model;
  if (config.kind === 'python') return `Python · ${config.metric} v${config.metric_version}`;
  return rules[config.rule] + (config.case_sensitive ? ' · case-sensitive' : '');
}

export async function mount(root, {api, html, notify, go, params, signal}) {
  const [revisions, {metrics, models}] = await Promise.all([
    api('evaluators'), api('evaluators/options')
  ]);
  if (signal.aborted) return;
  const id = params.get('id');
  const current = revisions.find(r => r.id === id);
  const latest = current && revisions.find(r => r.name === current.name);
  const next = (latest?.version || 0) + 1;
  const config = current?.config || {kind:'offline'};
  const metric = config.kind === 'python' ? config.metric + '@' + config.metric_version : 'token-f1@2';
  const find = selector => root.querySelector(selector);
  const jobLink = revision => revision.available
    ? html`<a href="#jobs?evaluator_id=${revision.id}">Use v${revision.version} in job →</a>`
    : html`<span class="badge red">Unavailable</span>`;

  root.innerHTML = html`<div class="title-row"><h1>Evaluators</h1>
    ${id ? html`<a class="btn" href="#evaluators">New evaluator</a>` : ''}</div>
    <div class="stack">
      ${id && !current ? html`<p class="error" role="alert">Version not found. Choose a saved version below.</p>` : ''}
      <div class="grid">
        <section class="panel padded stack" aria-label="Evaluator editor">
          <div class="row"><h2>${current ? 'Edit from v' + current.version : 'New evaluator'}</h2>
            <span class="badge">Draft · v${next}</span></div>
          <form id="editor">
            <label class="field">Evaluator name<input name="name" required maxlength="100"
              placeholder="e.g. Answer accuracy" value="${current?.name}"></label>
            <label class="field">Evaluator type<select name="kind">
              <option value="offline">Offline rule</option>
              <option value="python">Python metric</option>
              <option value="ollama">Ollama rubric</option>
            </select></label>
            <div class="stack" id="offline">
              <label class="field">Rule<select name="rule">${Object.entries(rules).map(([v,label]) =>
                html`<option value="${v}">${label}</option>`)}</select></label>
              <p class="muted" id="rule-hint"></p>
              <label class="field" id="words">Keywords · one per line
                <textarea rows="4" name="keywords" required placeholder="Paris&#10;France">${config.keywords?.join('\n')}</textarea></label>
              <label><input type="checkbox" name="sensitive"> Case sensitive</label>
            </div>
            <div class="stack" id="python">
              <label class="field">Metric version<select name="metric" required>
                ${!metrics.some(m => metricId(m) === metric)
                  ? html`<option value="">${metric} · unavailable</option>` : ''}
                ${metrics.map(m => html`<option value="${metricId(m)}">${m.name} · v${m.version}</option>`)}
              </select></label>
              <p class="muted" id="metric-hint"></p>
            </div>
            <div class="stack" id="ollama">
              <label class="field">Ollama model<select name="model" required>
                ${config.model && !models.includes(config.model)
                  ? html`<option value="">${config.model} · unavailable</option>`
                  : !models.length ? html`<option value="">No models configured</option>` : ''}
                ${models.map(m => html`<option value="${m}">${m}</option>`)}
              </select></label>
              <p class="muted">${models.length
                ? 'The configured Ollama server receives the input, reference and answer. It returns a verdict and a reason.'
                : 'Set OLLAMA_MODEL or OLLAMA_MODELS on the server to test and save a rubric.'}</p>
              <label class="field">Grading rubric<textarea name="rubric" rows="6" required
                maxlength="8000">${config.rubric || preset}</textarea></label>
            </div>
            <label class="field" id="minimum">Minimum score per case (%)
              <input type="number" required name="threshold" min="0" max="100" step="any"
                value="${Number(((config.threshold ?? 1) * 100).toPrecision(15))}"></label>
            <small>This replaces the dataset’s answer check. Expected tool calls still apply.</small>
            <p class="error" role="alert"></p>
            <div class="row"><button class="btn primary" type="submit">Save v${next}</button>
              ${current ? jobLink(current) : html`<small>Saved versions cannot be changed.</small>`}</div>
          </form>
        </section>
        <section class="panel padded stack" aria-label="Try evaluator">
          <div class="row"><h2>Try evaluator</h2><span class="badge">No run saved</span></div>
          <form id="example">
            <label class="field">Example format<select name="format">
              <option value="text">Plain text</option><option value="json">JSON values</option>
            </select></label>
            <label class="field">Input<textarea name="prompt" rows="2">What is the capital of France?</textarea></label>
            <label class="field">Reference<textarea name="reference" rows="2">Paris</textarea></label>
            <label class="field">Agent answer<textarea name="answer" rows="3">Paris</textarea></label>
            <div class="row"><button class="btn" type="submit">Test draft</button>
              <div role="status" id="verdict"></div></div>
            <p class="error" role="alert"></p>
          </form>
        </section>
      </div>
      <section class="panel" aria-label="Version history">
        <div class="heading row"><h2>Version history</h2>
          ${revisions.length ? html`<input type="search" aria-label="Find evaluator" placeholder="Find evaluator">` : ''}
        </div>
        <div class="scroll" id="versions"></div>
      </section>
    </div>`;

  const editor = find('#editor'), fields = editor.elements;
  const example = find('#example'), sample = example.elements;
  const result = find('#verdict');
  const save = editor.querySelector('button'), test = example.querySelector('button');
  const saveError = editor.querySelector('.error'), testError = example.querySelector('.error');
  fields.name.readOnly = !!current;
  fields.kind.value = config.kind;
  fields.rule.value = config.rule || 'exact';
  fields.sensitive.checked = !!config.case_sensitive;
  if (metrics.some(m => metricId(m) === metric)) fields.metric.value = metric;
  if (models.includes(config.model)) fields.model.value = config.model;
  let saving = false, testing = false, generation = 0;

  function configure() {
    const kind = fields.kind.value, rule = fields.rule.value;
    for (const section of ['offline', 'python', 'ollama']) {
      const group = find('#' + section);
      group.hidden = section !== kind;
      for (const input of group.querySelectorAll('input, select, textarea')) input.disabled = group.hidden;
    }
    find('#words').hidden = fields.keywords.disabled = kind !== 'offline' || rule !== 'keywords';
    find('#minimum').hidden = fields.threshold.disabled = kind === 'ollama';
    find('#rule-hint').textContent = hints[rule];
    const hintsByMetric = {
      'token-f1@1':'Legacy word overlap ignores signs, order and JSON types. Use v2 for signed numbers.',
      'token-f1@2':'Measures word overlap, including signed numbers. JSON uses exact matching. Word order and meaning are not checked.'
    };
    find('#metric-hint').textContent = hintsByMetric[fields.metric.value] || 'Only registered metrics can run.';
    const unavailable = (kind === 'ollama' && !fields.model.value) || (kind === 'python' && !fields.metric.value);
    save.disabled = test.disabled = unavailable || saving || testing;
  }

  function settings() {
    const kind = fields.kind.value;
    if (kind === 'ollama') return {kind, model:fields.model.value, rubric:fields.rubric.value.trim()};
    const threshold = config.threshold != null && fields.threshold.value === fields.threshold.defaultValue
      ? config.threshold : rateFromPercent(fields.threshold.value);
    if (!threshold) throw Error('Enter a threshold greater than 0%.');
    if (kind === 'python') {
      const [metric, metric_version] = fields.metric.value.split('@');
      return {kind, threshold, metric, metric_version};
    }
    const rule = fields.rule.value;
    let keywords = [];
    if (rule === 'keywords') {
      keywords = config.rule === rule && fields.keywords.value === fields.keywords.defaultValue
        ? config.keywords : fields.keywords.value.split('\n').map(s => s.trim()).filter(Boolean);
    }
    return {kind, rule, keywords, case_sensitive:fields.sensitive.checked, threshold};
  }

  function clearTrial() {
    generation++;
    result.replaceChildren();
    testError.textContent = '';
  }
  editor.oninput = event => {
    saveError.textContent = '';
    if (event.target === fields.name) return;
    clearTrial();
    configure();
  };
  example.oninput = clearTrial;
  sample.format.onchange = () => {
    for (const field of [sample.prompt, sample.reference, sample.answer]) {
      if (sample.format.value === 'json') field.value = JSON.stringify(field.value);
      else {
        try {
          const value = JSON.parse(field.value);
          if (typeof value === 'string') field.value = value;
        } catch { /* Keep unfinished input as plain text. */ }
      }
    }
  };

  function valueOf(field, label) {
    if (sample.format.value === 'text') return field.value;
    try { return readResponse(field.value); }
    catch {
      field.focus();
      throw Error(label + ' must be valid JSON. Put strings in double quotes.');
    }
  }

  example.onsubmit = async event => {
    event.preventDefault();
    if (test.disabled) return;
    clearTrial();
    for (const field of fields) {
      if (field !== fields.name && !field.reportValidity()) return;
    }
    const ticket = generation;
    testing = true;
    configure();
    test.textContent = 'Testing…';
    try {
      const body = {
        config:settings(),
        case:{id:'example', input:valueOf(sample.prompt, 'Input'), expected:valueOf(sample.reference, 'Reference')},
        prediction:{id:'example', output:valueOf(sample.answer, 'Agent answer')}
      };
      const row = await api('evaluators/test', {body});
      if (signal.aborted || ticket !== generation) return;
      if (row.judge_error || row.error) throw Error(row.judge_error || row.error);
      result.innerHTML = html`<span class="badge ${row.passed ? 'green' : 'red'}">
        ${row.passed ? 'Passed' : 'Failed'} · ${percent(row.metric_score)}</span>
        <p class="muted">${row.reason}</p>`;
    } catch (error) {
      if (!signal.aborted && ticket === generation) testError.textContent = error.message;
    } finally {
      testing = false;
      test.textContent = 'Test draft';
      configure();
    }
  };

  editor.onsubmit = async event => {
    event.preventDefault();
    if (save.disabled) return;
    editor.inert = saving = true;
    configure();
    saveError.textContent = '';
    try {
      const body = {name:current?.name ?? fields.name.value.trim(), config:settings(), previous_id:latest?.id ?? null};
      const revision = await api('evaluators', {body});
      if (signal.aborted) return;
      notify(revision.name + ' · v' + revision.version + ' saved');
      go('evaluators', {id:revision.id});
    } catch (error) {
      if (signal.aborted) return;
      editor.inert = saving = false;
      saveError.textContent = error.message;
      configure();
    }
  };

  function history(query = '') {
    const rows = revisions.filter(r => r.name.toLowerCase().includes(query.trim().toLowerCase()));
    find('#versions').innerHTML = !rows.length
      ? html`<p class="note">${revisions.length ? 'No matching evaluators.' : 'Save your first draft to use it in a job.'}</p>`
      : html`<table><thead><tr><th>Evaluator</th><th>Method</th><th>Minimum</th><th>Saved</th><th>Action</th></tr></thead>
        <tbody>${rows.map(r => html`<tr>
          <td><a href="#evaluators?id=${r.id}" aria-current="${r.id === id}">${r.name} · v${r.version}</a>
            ${r.id === id ? html`<span class="badge">Open</span>` : ''}</td>
          <td>${describe(r.config)}</td><td>${r.kind === 'ollama' ? 'Pass' : percent(r.config.threshold)}</td>
          <td>${new Date(r.created_at).toLocaleString()}</td><td>${jobLink(r)}</td>
        </tr>`)}</tbody></table>`;
  }
  const search = find('[type=search]');
  if (search) search.oninput = () => history(search.value);
  history();
  configure();
}
