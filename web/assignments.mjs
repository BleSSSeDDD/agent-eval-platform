import {html, evidence} from './ui.mjs';
import {canEdit, projectLink} from './access.mjs';
import {guardReview} from './review.mjs';

const date = value => new Date(value).toLocaleString(undefined, {dateStyle:'medium',timeStyle:'short'});
const labels = {yes:'Correct', no:'Incorrect', unknown:'Unsure'};
const shortId = id => id.slice(0,8);

function newAssignment(runs, selected, {team, candidates, assignments}, keepDraft) {
  const missing = !runs.length ? html`<p>Run a judge or evaluator first to assign answers for review.
    <a href="#jobs">Open runs &amp; jobs</a></p>` :
    team && candidates.length < 3 ? html`<p>Ask a project admin to give three people the reviewer role in
    <a href="#workspace">Workspace</a>.</p>` : '';
  if (missing && !keepDraft) return missing;
  return html`<details class="panel padded assignment-create" ${assignments.length ? '' : 'open'}>
    <summary>New assignment</summary>
    <form aria-label="New assignment">
      ${missing}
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
      <div class="tools"><button class="btn primary" ${missing ? 'disabled' : ''}>Assign reviews</button></div>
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
    ${done} / ${total} saved${task.previous?.length ? ' in total' : ''}</span>` : html`<span class="muted">No disputes yet</span>`;
}

function replacement({id,resolved}, person, candidates) {
  if (!person.replaceable) return '';
  const reopen = person.role === 'arbiter' && person.done > resolved;
  if (!candidates.length) return html`<small class="assignment-replace">To reassign, ask an admin to add another reviewer in
    <a href="#workspace">Workspace</a>.</small>`;
  return html`<form class="assignment-replace tools" data-id="${id}" data-reviewer="${person.reviewer}">
    <select name="replacement" required aria-label="Replacement for ${person.reviewer}">
      <option value="">Select a reviewer</option>
      ${candidates.map(name => html`<option value="${name}">${name}</option>`)}
    </select>
    <button class="btn" aria-label="Reassign remaining cards from ${person.reviewer}">Reassign</button>
    ${reopen ? html`<small>The new arbiter will review open disputes, including “Unsure” votes (${person.done-resolved}). Earlier votes stay in past revisions.</small>` : ''}
    <span class="error" role="alert"></span>
  </form>`;
}

function campaign(item, {team,candidates}, run) {
  const {id, created_at, run_id, progress:people, disputes, resolved, excluded} = item;
  const ready = people.filter(p => p.role === 'reviewer').every(p => p.done > 0);
  const participants = people.map(p => p.reviewer).concat(item.previous_reviewers || [], item.blocked_reviewers || []);
  const assigned = new Set(participants.map(name => name.toLowerCase()));
  const available = team ? candidates.filter(name => !assigned.has(name.toLowerCase())) : [];
  return html`<section class="assignment-group" aria-labelledby="assignment-${id}">
    <div class="row">
      <div><h2 tabindex="-1" id="assignment-${id}">${created_at ? (run?.version || 'Run')+' · '+shortId(run_id) : 'Answer quality · Exercise'}</h2>
        ${item.status ? html`<strong>${item.status === 'final' ? 'Final' : 'Draft'} · Revision ${item.revision}</strong> · ` : ''}
        <small>${created_at ? 'Assignment '+shortId(id) : 'Synthetic data'}${excluded ? ' · ' + excluded + ' excluded' : ''}
          ${item.updated ? ' · Updated ' + date(item.updated) : created_at ? ' · ' + date(created_at) : ''}</small>
      </div>
      ${ready ? html`<a href="${projectLink('./validation.html')}#assignment=${encodeURIComponent(id)}">Compare with judge</a>` :
        html`<small>Comparison opens after both reviewers start.</small>`}
    </div>
    ${item.guidance ? html`<details><summary>Review guidance</summary>
      <p class="evidence-text" dir="auto">${item.guidance}</p></details>` : ''}
    ${people.map((p,i) => html`<div class="assignment-person">
      <div><span class="muted">${p.role === 'arbiter' ? 'Arbiter' : 'Reviewer ' + (i+1)}</span>
        <bdi>${p.reviewer}</bdi>${p.available === false ? html` <strong>· Unavailable</strong>` : ''}
        ${p.previous?.map(row => html`<small class="previous-votes">Previously · <bdi>${row.reviewer}</bdi> · ${row.done} saved${row.reopened ? ' · ' + row.reopened + ' reopened' : ''}</small>`)}</div>
      ${progress(p)}
      ${team ? replacement(item,p,available) : queueLink(id,p,team)}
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

async function create(form, {api, signal, notify, go}) {
  const data = new FormData(form);
  const names = [0,1,2].map(i => data.get('person' + i).trim());
  if (names.includes('') || new Set(names.map(s => s.toLowerCase())).size !== 3) {
    throw Error('Choose three different people.');
  }
  const body = {run_id:data.get('run'), reviewers:names.slice(0,2), arbiter:names[2],
    guidance:data.get('guidance').trim()};
  await api('assignments',{body});
  if (signal.aborted) return;
  notify('Reviews assigned');
  go('assignments',{run:body.run_id});
}

function restoreDraft(form, previous) {
  form.closest('details').open = previous.closest('details').open;
  for (const [name,value] of new FormData(previous)) {
    const field = form.elements.namedItem(name);
    field.value = value;
    if (field.tagName === 'SELECT' && field.selectedIndex < 0 && value) {
      // The selected reviewer or run disappeared while the form was open.
      field.add(new Option(value + ' · unavailable', '', false, true), 0);
    }
  }
}

async function list(root, context) {
  const {config,api,signal,params,go,notify} = context;
  const organizer = canEdit(config.role);
  const [data,runs] = await Promise.all([api('assignments'), organizer ? api('runs') : []]);
  if (signal.aborted) return;
  const previous = root.querySelector('.assignment-create form');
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
      ${organizer && !config.exercise ? newAssignment(judged,selected,data,previous) : ''}
      ${assignments.length ? html`<div class="panel">
        ${assignments.map(a => organizer ? campaign(a,data,byId.get(a.run_id)) : personal(a))}
      </div>` : organizer ? '' : html`<p>No assignments yet. Your reviews will appear here when an editor assigns them.</p>`}
    </div>`;
  if (previous) restoreDraft(root.querySelector('.assignment-create form'),previous);
  const refresh = root.querySelector('[data-refresh]');
  refresh.onclick = async () => {
    root.inert = true;
    try {
      await list(root,context);
    } catch (issue) {
      if (!signal.aborted) notify(issue.message);
    } finally {
      root.inert = false;
      if (!signal.aborted) root.querySelector('[data-refresh]').focus({preventScroll:true});
    }
  };
  if (config.exercise) root.querySelector('[data-reset]').onclick = () => {
    if (!confirm('Reset the sample votes in this tab?')) return;
    config.reset();
    go('assignments');
  };
  root.onsubmit = async event => {
    event.preventDefault();
    if (root.inert) return;
    const form = event.target;
    const error = form.querySelector('[role=alert]');
    error.textContent = '';
    root.inert = true;
    form.setAttribute('aria-busy','true');
    let focus = form.querySelector('button');
    try {
      const {id, reviewer} = form.dataset;
      if (!id) return await create(form,context);
      const replacement = form.elements.replacement.value;
      const updated = await api('assignments/'+encodeURIComponent(id)+'/replace',
        {method:'PUT',body:{reviewer,replacement}});
      if (signal.aborted) return;
      form.closest('.assignment-group').outerHTML = campaign(updated,data,byId.get(updated.run_id));
      focus = document.getElementById('assignment-'+id);
      notify('Remaining cards assigned to ' + replacement + '. Previous votes kept.');
    } catch (issue) {
      if (!signal.aborted) error.textContent = issue.message;
    } finally {
      root.inert = false;
      form.removeAttribute('aria-busy');
      if (!signal.aborted) focus.focus();
    }
  };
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
  const path = endpoint + '/queue' + query;
  let queue = await api(path);
  if (signal.aborted) return;
  const {role,reviewer,guidance} = queue;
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
    const {cards} = queue;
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
    const card = queue.cards[index];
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
      let saved = false;
      try {
        await api(endpoint + '/votes/' + encodeURIComponent(card.key), {method:'PUT',body});
        if (signal.aborted) return;
        dirty = false;
        saved = true;
        let next;
        if (role === 'arbiter' && queue.done + 1 === queue.total) {
          // Other reviewers can add disputes while this case is open.
          queue = await api(path);
          if (signal.aborted) return;
          index = queue.cards.findIndex(c => c.key === card.key);
          next = pending(0);
        } else {
          card.vote = body.vote;
          queue.done++;
          next = pending(index+1);
        }
        content.inert = false;
        show(next < 0 ? index : next);
      } catch (issue) {
        if (!signal.aborted) {
          error.textContent = saved ? 'Vote saved. Refresh to check for new disputes.' : issue.message;
          if (saved || issue.status === 409) {
            dirty = false;
            if (!saved) form.reset();
            if (saved) content.querySelectorAll('button').forEach(button => { button.disabled = true; });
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
