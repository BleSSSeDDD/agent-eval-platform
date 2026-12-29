import {rateFromPercent} from './ui.mjs';

const rows = [
  ['Pass rate', 'min_pass', 'max_pass_drop', 'rate'],
  ['Coverage', 'min_coverage', 'max_coverage_drop', 'rate'],
  ['Errors', 'max_errors', 'max_error_increase', 'count'],
  ['Latency p95 · ms', 'max_p95_ms', 'max_p95_increase_ms'],
  ['Cost · USD', 'max_cost_usd', 'max_cost_increase_usd'],
  ['Total tokens', 'max_tokens', 'max_token_increase', 'count'],
  ['Regressions', null, 'max_regressions', 'count']
];

function fields(html) {
  function field(key, label, type, delta) {
    if (!key) return html`<span aria-hidden="true">—</span>`;
    const rate = type === 'rate';
    const unit = rate ? (delta ? 'pp' : '%') : '';
    const action = rate ? (delta ? 'Max drop' : 'Min') :
      (delta && key !== 'max_regressions' ? 'Max increase' : 'Max');
    return html`<label class="ci-limit"><input type="number" min="0" name="${key}"
      step="${type === 'count' ? 1 : 'any'}" max="${rate ? 100 : Number.MAX_SAFE_INTEGER}"
      aria-label="${action} · ${label}${unit && ' · ' + unit}" placeholder="Off">
      ${unit ? html`<span>${unit}</span>` : ''}</label>`;
  }
  return html`<div class="ci-limits">
    <strong>Metric</strong><strong>Candidate</strong><strong>vs baseline</strong>
    ${rows.map(([label, absolute, relative, type]) => html`
      <span>${label}</span>${field(absolute, label, type, false)}${field(relative, label, type, true)}`)}
  </div>`;
}

function download(name, text) {
  const link = document.createElement('a');
  link.href = URL.createObjectURL(new Blob([text], {type:'application/json'}));
  link.download = name + '.json';
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 1000);
}

// Shift the shortest round-tripping decimal representation. Rounding a
// saved 2/3 rate up when editing a different field would flip a pass to fail.
function asPercent(rate) {
  const [mantissa, exponent] = String(rate).split('e');
  if (exponent) return mantissa + 'e' + (Number(exponent) + 2);
  const [whole, fraction = ''] = mantissa.replace('-', '').split('.');
  const digits = fraction.padEnd(2, '0');
  const integral = Number(whole + digits.slice(0, 2));
  return (rate < 0 ? '-' : '') + integral + (digits.length > 2 ? '.' + digits.slice(2) : '');
}

function showValue(rule, value) {
  if (value == null) return 'Missing';
  if (rule.startsWith('min_')) return asPercent(value) + '%';
  if (rule.endsWith('_drop')) return asPercent(value) + ' pp';
  return String(value);
}

function decision(html, result) {
  const {candidate, baseline, comparison, policy, checks, passed} = result;
  const route = './#runs/' + candidate.id + '?baseline=' + (baseline?.id || '');
  const badge = ok => html`<span class="badge ${ok ? 'green' : 'red'}">${ok ? 'Pass' : 'Fail'}</span>`;
  return html`<div class="row">
      <h2>Decision ${badge(passed)}</h2>
      <button type="button" class="btn" data-export="decision">Decision JSON</button>
    </div>
    <div><strong>${policy.name} · ${policy.id ? 'v' + policy.version : 'Draft'}</strong>
      <p class="muted">${checks.filter(c => c.passed).length} of ${checks.length} checks passed</p></div>
    <div class="ci-checks">
      ${checks.map(({rule, label, passed, reason, value, operator, limit}) => html`
        <div class="ci-check">
          <div>${label}<small>${showValue(rule, value)} · limit ${operator === '>=' ? '≥' : '≤'} ${showValue(rule, limit)}</small></div>
          ${badge(passed)}
          ${reason ? html`<p class="error">${reason}</p>` : ''}
        </div>`)}
    </div>
    <div class="stack">
      <div class="row"><a href="${route}">Inspect candidate ↗</a>
        <span>${candidate.passed}/${candidate.total} passed · ${candidate.scored} scored</span></div>
      ${baseline ? html`<div class="row">
          <a href="./#runs/${baseline.id}">Inspect baseline ↗</a>
          <span>${baseline.passed}/${baseline.total} passed · ${baseline.scored} scored</span>
        </div>
        <div class="tools">
          <a href="${route}&filter=Regression">${comparison.regressions.length} regressed</a>
          <a href="${route}&filter=Improved">${comparison.improvements.length} improved</a>
          <span class="muted">${comparison.excluded?.length || 0} unscored pairs</span>
        </div>` : ''}
    </div>`;
}

export async function mount(root, {api, html, notify, params, signal, config}) {
  const [runs, revisions, datasets] = await Promise.all([api('runs'), api('quality/policies'), api('datasets')]);
  if (signal.aborted) return;
  const editable = ['admin','editor'].includes(config.role ?? 'admin');
  const names = new Map(datasets.map(d => [d.id,d.name]));
  const runOption = run => html`<option value="${run.id}">${run.version} · ${names.get(run.dataset_id) || run.dataset_id} · ${run.id.slice(0,8)}</option>`;
  const candidate = runs.find(r => r.id === params.get('run')) || runs[0];
  const initialPolicy = params.get('policy') ?? revisions.reduce((latest, item) =>
    !latest || item.created_at > latest.created_at ? item : latest, null)?.id;
  function choices(selected) {
    return runs.filter(other => selected.id !== other.id &&
      ['dataset_id','judge_model','evaluator_id','evaluator_name','evaluator_version','evaluator_threshold']
        .every(key => selected[key] === other[key]));
  }
  if ((params.get('run') && params.get('run') !== candidate?.id) ||
      (params.get('baseline') && !choices(candidate).some(r => r.id === params.get('baseline'))) ||
      (initialPolicy && !revisions.some(p => p.id === initialPolicy))) {
    root.innerHTML = html`<div class="title-row"><h1>Quality gates</h1></div>
      <div class="panel padded stack" role="alert">
        <p>Run or policy unavailable. The baseline must use the same dataset and evaluator.</p>
        <a href="#ci">Clear selection</a>
      </div>`;
    return;
  }
  root.innerHTML = html`<div class="title-row"><h1>Quality gates</h1><a href="#jobs">Run an evaluation ↗</a></div>
    <form class="ci stack">
      <section class="panel padded ci-select" aria-label="Run selection">
        ${runs.length ? html`
          <label class="field">Candidate<select name="run">${runs.map(runOption)}</select></label>
          <label class="field">Baseline<select name="baseline"></select></label>` :
          html`<div><h2>No completed runs</h2><p class="muted">Set limits now or <a href="#jobs">start a run</a> to try a gate.</p></div>`}
        <label class="field">Policy version<select name="revision"></select></label>
      </section>
      <div class="grid">
        <section class="panel padded stack" aria-label="Policy editor">
          <div class="row"><h2>Limits</h2><button class="btn" type="button" data-export="policy">Policy JSON</button></div>
          <label class="field">Policy name<input name="title" maxlength="100" required></label>
          <p class="muted">Set minimum pass rate and coverage, then upper limits for other metrics.
            Leave a field blank to disable its check.</p>
          ${fields(html)}
          <small>Changes cap the drop in percentage points (pp) or the increase in other units.
            Zero allows no deterioration. Missing measurements fail enabled checks.</small>
          <div class="tools">
            ${candidate ? html`<button class="btn primary" type="submit" value="check">Check run</button>` : ''}
            ${editable ? html`<button class="btn" type="submit" value="save">Save policy</button>` : ''}
          </div>
          <p class="error" role="alert"></p>
        </section>
        <div class="stack">
          <section aria-label="Gate decision" class="panel padded stack" aria-live="polite"></section>
          <details class="panel padded"><summary>Run in CI</summary>
            <div class="stack ci-command">
              <p>Export the policy and the selected reports, then run this command in the project directory.</p>
              <div class="tools">
                <button type="button" data-export="candidate" class="btn">Candidate JSON</button>
                <button type="button" data-export="baseline" class="btn">Baseline JSON</button>
              </div>
              <pre></pre>
              <small>Standard output contains the Markdown summary. Exit codes are 0 for pass, 1 for fail and 2 for invalid input or output.</small>
            </div>
          </details>
        </div>
      </div>
    </form>`;

  const form = root.querySelector('form');
  const find = selector => form.querySelector(selector);
  const el = key => form.elements.namedItem(key);
  const view = find('[aria-label="Gate decision"]');
  const error = find('[role=alert]');
  const save = find('[value=save]');
  const starter = {name:'Release', limits:{min_pass:1, min_coverage:1, max_errors:0}};
  const current = () => revisions.find(p => p.id === el('revision').value);
  let result, dirty, request = 0;

  function runOptions(preferred) {
    if (candidate) {
      const options = choices(runs.find(r => r.id === el('run').value));
      el('baseline').innerHTML = html`<option value="">No baseline</option>${options.map(runOption)}`;
      el('baseline').value = preferred ?? options[0]?.id ?? '';
    }
    const hasBase = !!el('baseline')?.value;
    find('[data-export=baseline]').hidden = !hasBase;
    find('[data-export=candidate]').hidden = !candidate;
    find('pre').textContent = 'python -m agent_eval.quality --candidate candidate.json' +
      (hasBase ? ' --baseline baseline.json' : '') + ' --policy policy.json --json decision.json';
  }
  function versions(id) {
    el('revision').innerHTML = html`<option value="">New policy</option>
      ${revisions.map(p => html`<option value="${p.id}">${p.name} · v${p.version}</option>`)}`;
    el('revision').value = id || '';
    const policy = current() || starter;
    el('title').value = policy.name;
    for (const [,absolute,relative,type] of rows) {
      for (const key of [absolute, relative].filter(Boolean)) {
        const value = policy.limits[key];
        el(key).value = value == null ? '' : type === 'rate' ? asPercent(value) : value;
      }
    }
    dirty = false;
  }
  function clearDecision() {
    ++request;
    error.textContent = '';
    result = null;
    view.innerHTML = html`<h2>Decision</h2><p class="muted">${candidate ?
      'Check the selected run to see which limits it meets.' : 'Complete a run to see results here.'}</p>`;
    if (save) {
      const version = current();
      const sameName = version && version.name === el('title').value.trim();
      save.textContent = sameName ? 'Save v' + (version.version + 1) : version ? 'Save as new policy' : 'Save policy';
      save.disabled = Boolean(version && !dirty);
    }
  }
  function draft() {
    const name = el('title').value.trim();
    if (!name) throw Error('Enter a policy name.');
    const limits = {};
    for (const [,absolute,relative,type] of rows) {
      for (const key of [absolute, relative].filter(Boolean)) {
        const input = el(key);
        if (input.value) limits[key] = type === 'rate' ? rateFromPercent(input.value) : input.valueAsNumber;
      }
    }
    if (!Object.keys(limits).length) throw Error('Enable at least one check.');
    return {name, limits};
  }
  async function check() {
    if (!candidate) return;
    const token = ++request;
    const revision = !dirty && current();
    const body = {
      run_id:el('run').value, baseline_id:el('baseline').value || null,
      ...(revision ? {policy_id:revision.id} : {policy:draft()})
    };
    view.innerHTML = html`<h2>Decision</h2><p>Checking evidence…</p>`;
    try {
      const data = await api('quality/check',{body});
      if (token !== request || signal.aborted) return;
      result = data;
      view.innerHTML = decision(html, result);
      if (revision) {
        const query = new URLSearchParams({run:body.run_id, baseline:body.baseline_id || '', policy:revision.id});
        history.replaceState(history.state, '', '#ci?' + query);
      }
    } catch (issue) {
      if (token === request && !signal.aborted) {
        clearDecision();
        error.textContent = issue.message;
      }
    }
  }

  if (candidate) el('run').value = candidate.id;
  runOptions(params.get('baseline'));
  if (el('baseline')?.value) starter.limits.max_regressions = 0;
  versions(initialPolicy);
  clearDecision();
  form.addEventListener('input', ({target}) => {
    if (target.tagName === 'SELECT') return;
    dirty = true;
    clearDecision();
  });
  form.addEventListener('change', ({target}) => {
    if (target.tagName !== 'SELECT') return;
    if (target === el('revision')) versions(target.value);
    else runOptions(target === el('baseline') ? target.value : undefined);
    clearDecision();
  });
  form.addEventListener('submit', async event => {
    event.preventDefault();
    error.textContent = '';
    try {
      if (event.submitter === save && save) {
        const body = draft();
        if (current()?.name === body.name) body.previous_id = current().id;
        form.inert = true;
        const saved = await api('quality/policies',{body});
        if (signal.aborted) return;
        revisions.unshift(saved);
        versions(saved.id);
        clearDecision();
        notify(saved.name + ' · v' + saved.version + ' saved');
      }
      await check();
    } catch (issue) {
      if (!signal.aborted) error.textContent = issue.message;
    } finally {
      form.inert = false;
    }
  });
  form.addEventListener('click', async event => {
    const kind = event.target.dataset.export;
    if (!kind) return;
    try {
      if (kind === 'policy') {
        if (!form.reportValidity()) return;
        const policy = (!dirty && current()) || draft();
        download(kind, JSON.stringify(policy, null, 2));
      } else if (kind === 'decision') {
        download(kind, JSON.stringify(result, null, 2));
      } else {
        const id = el(kind === 'candidate' ? 'run' : 'baseline').value;
        const raw = await api('runs/' + id + '/export',{raw:true});
        if (!signal.aborted) download(kind, raw);
      }
    } catch (issue) {
      if (!signal.aborted) error.textContent = issue.message;
    }
  });
  await check();
}
