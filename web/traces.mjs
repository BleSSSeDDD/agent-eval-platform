import {html} from './ui.mjs';

const kinds = {agent:'Agent', tool:'Tool', llm:'LLM', step:'Step'};
const checks = {
  unchecked:'No expectation', matched:'Matched', extra:'Extra call',
  changed:'Arguments differ', wrong_tool:'Wrong tool', missing:'Missing call'
};
const mismatch = call => call && !['matched', 'unchecked'].includes(call.status);
const number = new Intl.NumberFormat('en-US', {maximumSignificantDigits:4});
const cost = n => n == null ? '—' : '$' + number.format(n);
const time = n => n == null ? '—' : number.format(n) + ' ms';
const count = (n, label) => n + ' ' + label + (n === 1 ? '' : 's');
const flag = (ok, label) => html`<span class="badge ${ok == null ? '' : ok ? 'green' : 'red'}">${label}</span>`;
const badge = ok => flag(ok, ok ? 'Passed' : 'Failed');

function controls(runs, query, page) {
  const {offset, limit, items, matched, trace} = page;
  const stamp = date => new Date(date).toLocaleString(undefined, {dateStyle:'medium',timeStyle:'short'});
  return html`<section class="panel padded trace-select" aria-label="Trace selection">
    <label class="field">Run<select name="run">
      ${runs.map(item => html`<option value="${item.id}">${item.version} · ${item.id.slice(0,8)} · ${stamp(item.created_at)}</option>`)}
    </select></label>
    <label class="field">Status<select name="filter">
      <option value="all">All cases</option><option value="failed">Failed</option>
      <option value="errors">Errors</option>
    </select></label>
    <form role="search"><label class="field">Search case IDs
      <input type="search" name="q" maxlength="96" placeholder="Type an ID" value="${query}">
    </label><button class="btn" type="submit">Find</button></form>
    ${trace ? html`<label class="field">Case<select name="case">
      ${items.map(item => html`<option value="${item.id}">${item.id} · ${item.error ? 'Error' : item.passed ? 'Passed' : 'Failed'}</option>`)}
    </select></label>` : ''}
    ${matched > limit ? html`<div class="tools trace-pages">
      <span class="muted">Cases ${offset+1}–${offset+items.length} of ${matched}</span>
      <button class="btn" data-offset="${offset-limit}" ${offset === 0 ? 'disabled' : ''}>Previous page</button>
      <button class="btn" data-offset="${offset+limit}" ${offset+limit >= matched ? 'disabled' : ''}>Next page</button>
    </div>` : ''}
  </section>`;
}

function usage(item) {
  return html`<div><dt>Input tokens</dt><dd>${item.input_tokens ?? '—'}</dd></div>
    <div><dt>Output tokens</dt><dd>${item.output_tokens ?? '—'}</dd></div>
    <div><dt>Cost</dt><dd>${cost(item.cost_usd)}</dd></div>`;
}

function overview(trace) {
  const calls = trace.calls.filter(c => c.index != null).length;
  return html`<section class="panel trace-overview" aria-label="Case overview">
    <div class="trace-heading">
      <div class="row"><div class="tools"><h2>${trace.id}</h2>${badge(trace.passed)}</div>
        <button class="btn" data-inspect="case">Case details</button></div>
      ${trace.error ? html`<p class="error">Agent error · ${trace.error}</p>` : ''}
      ${trace.judge_error ? html`<p class="error">Judge error · ${trace.judge_error}</p>` : ''}
      <div class="tools muted">${count(trace.spans.length, 'span')} · ${count(calls, 'tool call')}
        ${trace.calls_ok == null ? '' : flag(trace.calls_ok, trace.calls_ok ? 'Calls match' : 'Calls differ')}
      </div>
    </div>
    <dl><div><dt>Case latency</dt><dd>${time(trace.latency_ms)}</dd></div>${usage(trace)}</dl>
  </section>`;
}

// Build a flat, pre-order view without inferring nesting from time intervals.
// A legacy call has no position on the clock, even when it has a duration.
function operations(trace) {
  const children = new Map(), measured = new Set(), rows = [];
  let end = 0;
  for (const span of trace.spans) {
    const parent = span.parent_id ?? null;
    if (!children.has(parent)) children.set(parent, []);
    children.get(parent).push(span);
    if (span.call_index != null) measured.add(span.call_index);
    end = Math.max(end, span.end_ms);
  }
  for (const group of children.values()) group.sort((a,b) => a.start_ms - b.start_ms);
  const stack = (children.get(null) ?? []).map(span => ({span,depth:0})).reverse();
  while (stack.length) {
    const {span, depth} = stack.pop();
    const group = children.get(span.id) ?? [];
    const key = String(rows.length);
    rows.push({key, span, name:span.name, kind:span.kind, depth, expandable:group.length > 0,
      call:trace.calls[span.call_index], duration:span.end_ms - span.start_ms});
    for (let i=group.length-1;i>=0;i--) stack.push({span:group[i], depth:depth+1});
  }
  for (const call of trace.calls) {
    if (measured.has(call.index)) continue;
    rows.push({key:String(rows.length), call, kind:'tool', name:call.name ?? call.expected_name,
      duration:call.latency_ms, depth:0});
  }
  return {rows, end};
}

function bar(item,end) {
  const {span} = item;
  if (!span) return html`<span class="trace-unknown muted">${item.call.status === 'missing' ? 'Missing' : 'No start'}</span>`;
  const x = end ? 100 * (span.start_ms / end) : 0;
  const width = end ? 100 * (item.duration / end) : 0;
  return html`<svg class="trace-lane" width="100%" height="20" aria-hidden="true">
    <line class="track" x1="0" x2="100%" y1="10" y2="10"></line>
    <rect x="${x}%" y="5" width="${width}%" height="10" rx="3"></rect>
    <line x1="${x}%" x2="${x}%" y1="6" y2="14"></line>
  </svg>`;
}

function operation(item, end, selected, folded) {
  const {name, key, kind, span, depth, call} = item;
  const warning = span?.error || mismatch(call);
  const detail = [
    kinds[kind], name, call?.index == null ? '' : 'Call ' + (call.index+1),
    span ? 'Start ' + time(span.start_ms) : '', span?.error, call && checks[call.status], time(item.duration)
  ].filter(Boolean).join(' · ');
  const indent = Math.min(depth,6) * 14 + (depth && !item.expandable ? 20 : 0);
  return html`<div class="trace-operation ${kind} ${warning ? 'warn' : ''}" data-depth="${depth}">
    <span class="trace-indent">
      ${depth ? html`<svg width="${indent}" height="22" aria-hidden="true"><path d="M${indent-8} 0v11h7"/></svg>` : ''}
      ${item.expandable ? html`<button aria-label="${folded ? 'Expand' : 'Collapse'} ${name}"
        aria-expanded="${!folded}" data-fold="${key}">${folded ? '▸' : '▾'}</button>` : ''}
    </span>
    <button data-inspect="${key}" aria-label="${detail}" title="${detail}" aria-pressed="${key === selected}">
      <span class="trace-name"><span class="trace-kind">${kinds[kind]}</span>
        <span class="trace-label">${name}</span>${warning ? html`<b>!</b>` : ''}</span>
      ${bar(item, end)}
      <span class="trace-duration">${time(item.duration)}</span>
    </button>
  </div>`;
}

function tree(data, selected, folded) {
  const {rows,end} = data;
  const timed = Boolean(rows[0]?.span);
  const content = [];
  let hideDeeperThan = Infinity, untimed = false;
  for (const item of rows) {
    if (item.depth > hideDeeperThan) continue;
    hideDeeperThan = folded.has(item.key) ? item.depth : Infinity;
    if (!item.span && !untimed) {
      untimed = true;
      content.push(html`<p class="trace-note muted">${timed ? 'Calls outside the timeline' :
        'No spans recorded. Only the call sequence and any reported durations are available.'}</p>`);
    }
    content.push(operation(item,end,selected,folded.has(item.key)));
  }
  return html`<div class="row heading">
    <h2>${timed ? 'Call tree' : 'Tool calls'}</h2>
    ${timed ? html`<span class="muted">Timeline · ms</span>` : ''}
  </div>
  ${rows.length ? html`<div class="trace-axis"><span>Operation</span>
      ${timed ? html`<span class="trace-scale"><span>0</span><span>${number.format(end)}</span></span>` : html`<span></span>`}
      <span>Duration</span></div>
    <div class="trace-rows">${content}</div>` :
    html`<p class="trace-note muted">No spans or tool calls recorded for this case.</p>`}`;
}

function payload(label, value, empty = 'Not captured') {
  return html`<div><h3>${label}</h3>${value == null ? html`<p class="muted">${empty}</p>` :
    html`<pre tabindex="0">${value}</pre>`}</div>`;
}

function callInspector(call, span, trace) {
  const expected = call.expected_index != null;
  const actual = call.index != null;
  return html`<div class="tools">
      ${flag(call.status === 'unchecked' ? null : !mismatch(call), checks[call.status])}
      ${call.status === 'unchecked' ? '' : html`<small>${trace.ordered ? 'Ordered' : 'Any order'}</small>`}
    </div>
    ${call.changed?.length ? html`<p class="trace-changes">Different fields · ${call.changed.map(key =>
      html`<code>${JSON.stringify(key)}</code>`)}</p>` : ''}
    <div class="trace-diff">
      ${expected ? payload('Expected #' + (call.expected_index+1) + ' · ' + call.expected_name, call.expected) : ''}
      ${actual ? payload('Actual #' + (call.index+1) + ' · ' + call.name, call.arguments) : ''}
    </div>
    ${actual ? payload('Tool output', span?.output) : ''}
    ${actual && !span ? html`<p class="muted">This call has no recorded start time or parent.</p>` : ''}`;
}

function caseInspector(run, trace) {
  return html`<div class="row"><h2 id="trace-inspector">Case details</h2>${badge(trace.passed)}</div>
    <div class="tools">${flag(trace.output_ok, trace.output_ok == null ? 'Output unchecked' :
      trace.output_ok ? 'Output matches' : 'Output differs')}
      ${trace.judge_ok == null ? '' : flag(trace.judge_ok, trace.judge_ok ? 'Judge passed' : 'Judge failed')}</div>
    <p class="muted">${run.evaluator_name ? run.evaluator_name + ' · v' + run.evaluator_version : 'Dataset rule · ' + trace.match}
      ${trace.metric_score == null ? '' : ' · Score ' + trace.metric_score}</p>
    ${run.judge_model ? html`<p class="muted">Judge model · ${run.judge_model}</p>` : ''}
    ${trace.reason ? html`<p>${trace.reason}</p>` : ''}
    ${payload('Case input', trace.input)}
    <div class="trace-diff">${payload('Expected output', trace.expected)}
      ${payload('Actual output', trace.output, 'No result')}</div>`;
}

function inspector(item, trace, run) {
  if (!item) return caseInspector(run,trace);
  const {span,call,kind,name,duration} = item;
  const tokens = span && ['input_tokens','output_tokens','cost_usd'].some(k => span[k] != null);
  return html`<div class="row"><h2 id="trace-inspector">${name}</h2><span class="badge">${kinds[kind]}</span></div>
    ${span?.error ? html`<p class="error">${kinds[kind]} error · ${span.error}</p>` : ''}
    <dl>
      ${span ? html`<div><dt>Start</dt><dd>${time(span.start_ms)}</dd></div>
        <div><dt>End</dt><dd>${time(span.end_ms)}</dd></div>` : ''}
      ${duration != null ? html`<div><dt>Duration</dt><dd>${time(duration)}</dd></div>` : ''}
    </dl>
    ${span && call?.latency_ms != null && time(call.latency_ms) !== time(duration)
      ? html`<p class="muted">Reported call latency · ${time(call.latency_ms)}</p>` : ''}
    ${span?.model || kind === 'llm' ? html`<p>Model · <strong>${span.model ?? 'Not recorded'}</strong></p>` : ''}
    ${tokens || kind === 'llm' ? html`<dl>${usage(span)}</dl>` : ''}
    ${call ? callInspector(call,span,trace) : html`${payload('Input',span.input)}${payload('Output',span.output)}`}`;
}

function explore(root, run, trace) {
  const data = operations(trace);
  const {rows} = data;
  const folded = new Set();
  const focus = rows.find(row => mismatch(row.call)) ?? rows.findLast(row => row.span?.error)
    ?? rows.find(row => row.kind === 'tool' || row.kind === 'llm') ?? rows[0];
  let selected = focus?.key ?? 'case';
  const list = root.querySelector('.trace-tree');
  const panel = root.querySelector('.trace-inspect');

  function inspect(key) {
    selected = key;
    for (const button of root.querySelectorAll('[data-inspect]')) {
      button.setAttribute('aria-pressed',String(button.dataset.inspect === key));
    }
    panel.innerHTML = inspector(rows[Number(key)],trace,run);
  }
  list.innerHTML = tree(data,selected,folded);
  inspect(selected);
  const rowsView = list.querySelector('.trace-rows');
  const current = rowsView?.querySelector('[aria-pressed=true]');
  if (current) {
    const distance = current.getBoundingClientRect().bottom - rowsView.getBoundingClientRect().bottom;
    if (distance > 0) rowsView.scrollTop += distance + rowsView.clientHeight / 2;
  }
  root.addEventListener('click', event => {
    const button = event.target.closest('button');
    if (!button) return;
    const {inspect:key, fold} = button.dataset;
    if (key != null) {
      inspect(key);
      if (matchMedia('(max-width:780px)').matches) {
        panel.scrollIntoView({block:'nearest'});
      }
    } else if (fold != null) {
      if (folded.has(fold)) folded.delete(fold);
      else folded.add(fold);
      const position = list.querySelector('.trace-rows').scrollTop;
      list.innerHTML = tree(data,selected,folded);
      if (!list.querySelector('[aria-pressed=true]') && selected !== 'case') inspect(fold);
      list.querySelector('.trace-rows').scrollTop = position;
      list.querySelector('[data-fold="' + fold + '"]').focus({preventScroll:true});
    }
  });
}

export async function mount(root, {api,params,go,signal}) {
  const runs = await api('runs');
  if (signal.aborted) return;
  const run = params.has('run') ? runs.find(r => r.id === params.get('run')) : runs[0];
  if (!run) {
    root.innerHTML = html`<div class="title-row"><h1>Trace explorer</h1></div>
      <section class="panel empty"><h2>${runs.length ? 'Run unavailable' : 'No runs yet'}</h2>
      <p>${runs.length ? 'Choose another run to inspect its cases.' : 'Run the demo or evaluate your agent to explore its calls.'}</p>
      <a class="btn primary" href="${runs.length ? '#traces' : '#jobs'}">${runs.length ? 'Choose a run' : 'Open runs & jobs'}</a></section>`;
    return;
  }
  const filter = ['failed','errors'].includes(params.get('filter')) ? params.get('filter') : 'all';
  const q = (params.get('q') ?? '').slice(0,96);
  const query = new URLSearchParams({filter,q});
  if (params.get('case')) query.set('case_id',params.get('case'));
  else if (params.has('offset')) query.set('offset',params.get('offset'));
  let page;
  try {
    page = await api('traces/' + run.id + '?' + query);
  } catch (error) {
    if (signal.aborted) return;
    if (![404,422].includes(error.status)) throw error;
    root.innerHTML = html`<div class="title-row"><h1>Trace explorer</h1></div>
      <section class="panel empty"><h2>Case unavailable</h2><p>${error.message}</p>
      <a class="btn" href="#traces?run=${run.id}">Show all cases</a></section>`;
    return;
  }
  if (signal.aborted) return;
  const {trace} = page;
  const state = {run:run.id,...(q ? {q} : {}),...(filter === 'all' ? {} : {filter})};
  const link = new URLSearchParams({...state,...(trace ? {case:trace.id} : {})});
  history.replaceState(history.state,'','#traces?' + link);
  root.classList.add('traces');
  root.innerHTML = html`<div class="title-row"><h1>Trace explorer</h1>
    <a class="btn" href="./#runs/${run.id}${trace ? '?case=' + trace.id : ''}">Open report ↗</a></div>
    <div class="stack">
      ${controls(runs, q, page)}
      ${trace ? html`${overview(trace)}
        <div class="trace-layout">
          <section aria-label="Operations" class="panel trace-tree"></section>
          <section aria-label="Inspector" class="panel padded trace-inspect" aria-live="polite"></section>
        </div>` : html`<section class="panel empty"><h2>No matching cases</h2>
          <p>Try a different ID or clear the filters.</p>
          <a class="btn" href="#traces?run=${run.id}">Show all cases</a></section>`}
    </div>`;
  const field = name => root.querySelector('[name="' + name + '"]');
  field('run').value = run.id;
  field('run').onchange = e => go('traces',{run:e.target.value});
  field('filter').value = filter;
  field('filter').onchange = e => go('traces',{...state,filter:e.target.value});
  root.querySelector('form').onsubmit = e => {
    e.preventDefault();
    go('traces',{...state,q:field('q').value.trim()});
  };
  if (trace) {
    field('case').value = trace.id;
    field('case').onchange = e => go('traces',{...state,case:e.target.value});
    for (const button of root.querySelectorAll('[data-offset]')) {
      button.onclick = () => go('traces',{...state,offset:button.dataset.offset});
    }
    explore(root,run,trace);
  }
}
