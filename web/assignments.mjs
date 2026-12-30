import {html, evidence} from './ui.mjs';
import {canEdit} from './access.mjs';
import {guardReview} from './review.mjs';

const date = value => new Date(value).toLocaleString(undefined, {dateStyle:'medium',timeStyle:'short'});
const labels = {yes:'Correct', no:'Incorrect', unknown:'Unsure'};
const shortId = id => id.slice(0,8);

function newAssignment(runs, selected, {team, candidates, assignments}) {
  if (!runs.length) return html`<p>Run a judge or evaluator first to assign answers for review.
    <a href="#jobs">Open runs &amp; jobs</a></p>`;
  if (team && candidates.length < 3) return html`<p>Ask a project admin to give three people the reviewer role in
    <a href="#workspace">Workspace</a>.</p>`;
  return html`<details class="panel padded assignment-create" ${assignments.length ? '' : 'open'}>
    <summary>New assignment</summary>
    <form aria-label="New assignment">
      <label class="field">Judged run
        <select name="run" required>
          ${selected && !runs.some(r => r.id === selected) ? html`<option value="">Choose a judged run</option>` : ''}
          ${runs.map(r => html`<option value="${r.id}" ${r.id === selected ? 'selected' : ''}>
            ${r.version} · ${shortId(r.id)} · ${date(r.created_at)}</option>`)}
        </select>
      </label>
      <div class="assignment-people">
        ${['Reviewer 1','Reviewer 2','Arbiter'].map((role,i) => html`<label class="field">${role}
          ${team ? html`<select name="person${i}" required>
            <option value="">Select a person</option>
            ${candidates.map(name => html`<option value="${name}">${name}</option>`)}
          </select>` : html`<input name="person${i}" maxlength="64" required autocomplete="off" placeholder="Local alias">`}
        </label>`)}
      </div>
      <p class="muted">Two people rate every answer independently. A third reviews disagreements.</p>
      <label class="field">Review guidance (optional)
        <textarea name="guidance" rows="2" maxlength="1000" placeholder="Describe what counts as correct. Leave out scores and model names."></textarea>
      </label>
      <p class="error" role="alert"></p>
      <div class="tools"><button class="btn primary">Assign reviews</button></div>
    </form>
  </details>`;
}

function queueLink(id, task, team) {
  const params = new URLSearchParams({id});
  if (!team) params.set('reviewer',task.reviewer);
  const title = task.role === 'arbiter' ? 'Open disputes' : 'Open queue';
  return html`<a class="btn" href="#assignments?${params}" aria-label="${title} for ${task.reviewer}">${title}</a>`;
}

function progress(task) {
  const {done, total} = task;
  return total ? html`<span class="assignment-count">
    <meter min="0" max="${total}" value="${done}" aria-label="Votes saved"></meter>
    ${done} / ${total} saved</span>` : html`<span class="muted">No disputes yet</span>`;
}

function campaign(item, team, run, project) {
  const {id, created_at, run_id, progress:people, disputes, resolved, excluded} = item;
  const ready = people.filter(p => p.role === 'reviewer').every(p => p.done > 0);
  const query = project && project !== 'default' ? '?project=' + encodeURIComponent(project) : '';
  return html`<section class="assignment-group" aria-labelledby="assignment-${id}">
    <div class="row">
      <div><h2 id="assignment-${id}">${created_at ? (run?.version || 'Run')+' · '+shortId(run_id) : 'Answer quality · Exercise'}</h2>
        <small>${created_at ? 'Assignment '+shortId(id)+' · '+date(created_at) : 'Synthetic data'}${excluded ? ' · ' + excluded + ' excluded' : ''}</small>
      </div>
      ${ready ? html`<a href="./validation.html${query}#assignment=${encodeURIComponent(id)}">Compare with judge</a>` :
        html`<small>Comparison opens after both reviewers start.</small>`}
    </div>
    ${item.guidance ? html`<details><summary>Review guidance</summary>
      <p class="evidence-text" dir="auto">${item.guidance}</p></details>` : ''}
    ${people.map((p,i) => html`<div class="assignment-person">
      <div><span class="muted">${p.role === 'arbiter' ? 'Arbiter' : 'Reviewer ' + (i+1)}</span>
        <bdi>${p.reviewer}</bdi></div>
      ${progress(p)}
      ${team ? '' : queueLink(id,p,team)}
    </div>`)}
    ${disputes ? html`<p>${resolved} of ${disputes} disputes resolved.
      ${resolved < disputes ? 'An “Unsure” vote leaves the dispute open.' : ''}</p>` : ''}
  </section>`;
}

function personal(item) {
  const {id, mine} = item;
  return html`<section class="assignment-group" aria-labelledby="assignment-${id}">
    <div class="row">
      <div><h2 id="assignment-${id}">${mine.role === 'arbiter' ? 'Disputes' : 'Blind review'} · ${shortId(id)}</h2>
        <small>${date(item.created_at)}</small></div>
      ${progress(mine)}
      ${queueLink(id,mine,true)}
    </div>
    ${item.guidance ? html`<p class="evidence-text" dir="auto">${item.guidance}</p>` : ''}
  </section>`;
}

function create(form, {api, signal, notify, go}) {
  form.onsubmit = async event => {
    event.preventDefault();
    if (form.inert) return;
    const error = form.querySelector('[role=alert]');
    const data = new FormData(form);
    const names = [0,1,2].map(i => data.get('person' + i).trim());
    if (names.includes('') || new Set(names.map(s => s.toLowerCase())).size !== 3) {
      error.textContent = 'Choose three different people.';
      return;
    }
    error.textContent = '';
    form.inert = true;
    form.setAttribute('aria-busy','true');
    try {
      const body = {run_id:data.get('run'), reviewers:names.slice(0,2), arbiter:names[2],
        guidance:data.get('guidance').trim()};
      await api('assignments',{body});
      if (signal.aborted) return;
      notify('Reviews assigned');
      go('assignments',{run:body.run_id});
    } catch (issue) {
      if (!signal.aborted) error.textContent = issue.message;
    } finally {
      form.inert = false;
      form.removeAttribute('aria-busy');
    }
  };
}

async function list(root, context) {
  const {config,api,signal,params,go} = context;
  const organizer = canEdit(config.role);
  const [data,runs] = await Promise.all([api('assignments'), organizer ? api('runs') : []]);
  if (signal.aborted) return;
  const {team,assignments} = data;
  const selected = params.get('run');
  const judged = runs.filter(r => r.judge_model || r.evaluator_id);
  const byId = new Map(judged.map(r => [r.id,r]));
  root.innerHTML = html`<div class="title-row">
      <h1>${organizer ? 'Review assignments' : 'My assignments'}</h1>
      <button class="btn" data-refresh>Refresh</button>
    </div>
    <div class="stack">
      ${config.exercise ? html`<div class="row"><p class="muted">Try a reviewer or settle a dispute. Votes stay in this tab.</p>
        <button class="btn" data-reset>Reset exercise</button></div>` : team ? '' : html`<p class="muted"><strong>Local practice.</strong>
        Anyone here can use another alias or inspect results. For blind review use team accounts or the offline form.</p>`}
      ${organizer && !config.exercise ? newAssignment(judged,selected,data) : ''}
      ${assignments.length ? html`<div class="panel">
        ${assignments.map(a => organizer ? campaign(a,team,byId.get(a.run_id),config.project?.id) : personal(a))}
      </div>` : organizer ? '' : html`<p>No assignments yet. Your reviews will appear here when an editor assigns them.</p>`}
    </div>`;
  root.querySelector('[data-refresh]').onclick = () => go('assignments',Object.fromEntries(params));
  if (config.exercise) root.querySelector('[data-reset]').onclick = () => {
    if (!confirm('Reset the sample votes in this tab?')) return;
    config.reset();
    go('assignments');
  };
  const form = root.querySelector('form');
  if (form) create(form,context);
}

function decision(card) {
  if (card.vote != null) return html`<p>Your vote · <strong>${labels[card.vote]}</strong></p>`;
  return html`<form class="review-vote" aria-label="Your vote">
    <fieldset><legend>Is the answer correct?</legend>
      <div class="tools">
        ${Object.entries(labels).map(([value,label]) => html`<label>
          <input type="radio" name="vote" value="${value}" required>${label}
        </label>`)}
      </div>
    </fieldset>
    <div class="tools"><button class="btn primary" disabled>Save vote</button>
      <small>Saved votes are final.</small></div>
    <p class="error" role="alert"></p>
  </form>`;
}

function caseView(queue, index) {
  const {cards, total, done, role} = queue;
  const card = cards[index];
  if (!card) return html`<p>No disputes yet. Refresh when the reviewers have submitted their votes.</p>`;
  return html`<div class="row">
      <h2 tabindex="-1">Case ${index+1} of ${total}</h2>
      <div class="tools">
        <button class="btn" data-previous ${index ? '' : 'disabled'}>Previous</button>
        <button class="btn" data-next ${index+1 < total ? '' : 'disabled'}>Next</button>
        ${done < total && card.vote != null ? html`<button class="btn" data-pending>Next unrated</button>` : ''}
      </div>
    </div>
    <div class="review-evidence"><h3>Input</h3>${evidence(card.input)}
      <div class="split"><div><h3>Reference</h3>${evidence(card.reference)}</div>
        <div><h3>Agent output</h3>${evidence(card.answer)}</div></div>
    </div>
    ${decision(card)}
    ${done === total ? html`<div class="row"><strong role="status">${role === 'arbiter' ?
      'All current disputes reviewed.' : 'Review complete.'}</strong><a href="#assignments">Back to assignments</a></div>` : ''}`;
}

async function review(root, {api,params,config,signal,go}) {
  const endpoint = 'assignments/' + encodeURIComponent(params.get('id'));
  const identity = config.user ? {} : {reviewer:params.get('reviewer') || ''};
  const query = config.user ? '' : '?' + new URLSearchParams(identity);
  const queue = await api(endpoint + '/queue' + query);
  if (signal.aborted) return;
  const {cards,role,reviewer,guidance} = queue;
  root.innerHTML = html`<div class="title-row">
      <h1>${role === 'arbiter' ? 'Disputes' : 'Blind review'}</h1>
      <div class="tools"><a href="#assignments">Assignments</a><button class="btn" data-refresh>Refresh</button></div>
    </div>
    <div class="panel padded stack">
      <div class="row"><strong><bdi>${reviewer}</bdi></strong><div data-count role="status"></div></div>
      ${guidance ? html`<div><h3>Review guidance</h3><p class="evidence-text" dir="auto">${guidance}</p></div>` : ''}
      <p class="muted">Rate the answer against the reference. ${role === 'arbiter' ?
        'An “Unsure” vote leaves the dispute open.' : 'Choose “Unsure” if evidence is missing.'}
        Avoid run reports until you finish voting.</p>
      <section class="assignment-case stack" aria-label="Review case"></section>
    </div>`;
  const content = root.querySelector('.assignment-case');
  const refresh = root.querySelector('[data-refresh]');
  const pending = start => {
    const next = cards.findIndex((c,i) => i >= start && c.vote == null);
    return next < 0 ? cards.findIndex(c => c.vote == null) : next;
  };
  let dirty = false;
  const discard = guardReview(signal, () => queue.done < queue.total, () => dirty, () => { dirty = false; });
  refresh.onclick = () => {
    if (discard()) go('assignments', Object.fromEntries(params));
  };

  function show(index, focus = true) {
    dirty = false;
    const card = cards[index];
    root.querySelector('[data-count]').innerHTML = progress(queue);
    content.innerHTML = caseView(queue,index);
    if (!card) return;
    if (focus) {
      const title = content.querySelector('h2');
      title.focus({preventScroll:true});
      const bounds = title.getBoundingClientRect();
      if (bounds.top < 0 || bounds.bottom > innerHeight) title.scrollIntoView({block:'start'});
    }
    const move = next => { if (discard()) show(next); };
    content.querySelector('[data-previous]').onclick = () => move(index-1);
    content.querySelector('[data-next]').onclick = () => move(index+1);
    const unrated = content.querySelector('[data-pending]');
    if (unrated) unrated.onclick = () => move(pending(index+1));
    const form = content.querySelector('form');
    if (!form) return;
    const error = form.querySelector('[role=alert]');
    form.onchange = () => {
      dirty = true;
      form.querySelector('button').disabled = false;
    };
    form.onsubmit = async event => {
      event.preventDefault();
      if (content.inert) return;
      const body = {...identity, vote:form.elements.vote.value};
      content.inert = refresh.disabled = true;
      content.setAttribute('aria-busy','true');
      error.textContent = '';
      try {
        await api(endpoint + '/votes/' + encodeURIComponent(card.key), {method:'PUT',body});
        if (signal.aborted) return;
        card.vote = body.vote;
        queue.done++;
        const next = pending(index+1);
        content.inert = false;
        show(next < 0 ? index : next);
      } catch (issue) {
        if (!signal.aborted) {
          error.textContent = issue.message;
          if (issue.status === 409) {
            dirty = false;
            form.reset();
            form.querySelector('fieldset').disabled = form.querySelector('button').disabled = true;
          }
        }
      } finally {
        content.inert = refresh.disabled = false;
        content.removeAttribute('aria-busy');
      }
    };
  }
  show(Math.max(0,pending(0)),false);
}

export async function mount(root, context) {
  root.classList.add('assignments');
  if (document.documentElement.hasAttribute('data-demo')) {
    const {previewQueue,resetExercise} = await import('./assignment-example.mjs');
    context = {...context,config:{exercise:true,reset:resetExercise},
      api:async (path,options) => path === 'runs' ? [] : previewQueue(path,options)};
  }
  if (context.config.role === 'viewer') {
    root.innerHTML = html`<div class="title-row"><h1>Review assignments</h1></div>
      <p>Ask a project admin for the reviewer role to receive assignments.</p>`;
    return;
  }
  if (!context.params.has('id')) return list(root,context);
  try {
    await review(root,context);
  } catch (issue) {
    if (![403,404,422].includes(issue.status)) throw issue;
    root.innerHTML = html`<div class="title-row"><h1>Assignment unavailable</h1></div>
      <div class="stack"><p role="alert">${issue.message}</p><a href="#assignments">Back to assignments</a></div>`;
  }
}
