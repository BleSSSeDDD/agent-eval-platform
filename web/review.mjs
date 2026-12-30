import {html, percent, evidence} from './ui.mjs';
import {canEdit, downloadReport, projectLink} from './access.mjs';

const label = vote => vote == null ? 'No vote' : vote ? 'Correct' : 'Incorrect';
const author = r => html`<bdi>${r.reviewer}</bdi>${r.local ? html` <small>local</small>` : ''}`;
const date = value => new Date(value).toLocaleString(undefined, {dateStyle:'medium',timeStyle:'short'});
const filters = [
  ['all','All cases'], ['pending','Awaiting my vote'],
  ['unreviewed','Unreviewed'], ['disagreements','Disagreements']
];

function progress({counts:c, pairs, blind}, open) {
  if (blind) return html`<span class="muted">${c.mine == null ? c.eligible + ' cases' :
    c.mine + ' / ' + c.eligible + ' reviewed by you'}</span>`;
  return html`<span>${c.reviewed} / ${c.eligible} reviewed</span>
    ${c.mine == null ? '' : html`<span>My votes · ${c.mine}</span>`}
    <span>Disagreements · ${c.disagreements}</span>
    <details class="review-agreement" ${open ? 'open' : ''}>
      <summary>Reviewer agreement ${c.overlap ? '· ' + percent(c.unanimous / c.overlap) : ''}</summary>
      <p>Unanimity counts cases with at least two votes across this run.
        Each pair is compared only on cases both reviewers rated.
        A dash means Cohen’s κ is undefined because both always chose the same label.</p>
      ${pairs.length ? html`<div class="scroll"><table aria-label="Pairwise agreement">
        <thead><tr><th>Reviewer A</th><th>Reviewer B</th><th>Agree / shared</th>
          <th>Agreement</th><th>Cohen’s κ</th></tr></thead>
        <tbody>${pairs.map(p => html`<tr><td>${author(p.left)}</td><td>${author(p.right)}</td>
          <td>${p.agreed} / ${p.shared}</td><td>${percent(p.agreement)}</td>
          <td>${p.kappa == null ? '—' : p.kappa.toFixed(3)}</td></tr>`)}</tbody>
      </table></div>` : html`<p>No pair has rated the same case yet.</p>`}
    </details>
  `;
}

function queue({matched, items, selected, offset, limit, reviewer, counts, blind}, q) {
  return html`<aside aria-label="Case queue">
    <div class="review-query">
      <label class="field">Queue filter<select name="filter">
        ${filters.filter(([id]) => !blind || id === 'all' || id === 'pending').map(([id,text]) => html`<option value="${id}"
          ${id === 'pending' && !reviewer ? 'disabled' : ''}>${text}</option>`)}
      </select></label>
      <form role="search"><input aria-label="Search case IDs" type="search" name="q"
        maxlength="96" placeholder="Search case IDs" value="${q}"><button class="btn">Find</button></form>
      ${counts.excluded ? html`<small>Excluded model errors · ${counts.excluded}</small>` : ''}
    </div>
    <div class="row review-pages">
      <small>${matched ? (offset + 1) + '–' + (offset + items.length) + ' of ' + matched : '0 cases'}</small>
      ${matched > limit ? html`<div class="tools">
        <button class="btn" aria-label="Previous page" data-offset="${offset-limit}" ${offset ? '' : 'disabled'}>←</button>
        <button class="btn" aria-label="Next page" data-offset="${offset+limit}" ${offset+limit < matched ? '' : 'disabled'}>→</button>
      </div>` : ''}
    </div>
    <div class="review-list">${items.map(row => {
      const votes = blind ? 0 : row.correct + row.incorrect;
      const split = row.correct && row.incorrect;
      return html`<button data-case="${row.id}" aria-pressed="${row.id === selected.id}">
        <span class="mono">${row.id}</span>
        ${row.mine || votes ? html`<small class="${split ? 'review-split' : ''}">${split ? 'Split' :
          row.mine ? 'Voted' : votes + (votes === 1 ? ' vote' : ' votes')}</small>` : ''}
      </button>`;
    })}</div>
  </aside>`;
}

function decision(reviewer, mine, role) {
  if (role === 'viewer') return html`<p class="muted">View only · Reviewers can add votes and comments.</p>`;
  if (!reviewer) return html`<p class="muted">Choose a local reviewer above to add your vote or comment.</p>`;
  return html`<form class="review-vote" aria-label="Your review">
    <fieldset><legend>Your vote · ${author(reviewer)}</legend>
      <div class="tools">${[true,false,null].map(value => html`
        <label><input type="radio" name="vote" value="${String(value)}"
          ${(mine?.human_ok ?? null) === value ? 'checked' : ''}>${label(value)}</label>`)}
      </div>
    </fieldset>
    <label class="field">Comment
      <textarea name="comment" rows="3" maxlength="4000" placeholder="Explain your decision or flag an issue"></textarea>
    </label>
    <div class="tools"><button class="btn primary" disabled>Save review</button>
      <small>${mine ? 'Last saved ' + date(mine.updated_at) : 'Votes and comments are visible to other reviewers.'}</small>
    </div>
    <p role="alert" class="error"></p>
  </form>`;
}

function verdicts({reviews,human_ok}, {correct,incorrect}, role, open) {
  const votes = reviews.filter(r => r.human_ok != null || r.comment);
  const majority = Math.max(correct,incorrect) >= 2 && correct !== incorrect;
  const outcome = correct > incorrect;
  const canPublish = ['admin','editor'].includes(role);
  return html`<section class="review-shared stack" aria-label="Shared label">
    <details class="review-notes" ${open ? 'open' : ''}>
      <summary>Reviews (${votes.length}) · ${correct} correct · ${incorrect} incorrect</summary>
      ${votes.map(r => html`<article>
        <div class="row"><strong>${author(r)}</strong>
          <span class="badge ${r.human_ok == null ? '' : r.human_ok ? 'green' : 'red'}">${label(r.human_ok)}</span></div>
        <small>${date(r.updated_at)}</small>
        ${r.comment ? html`<p dir="auto">${r.comment}</p>` : ''}
      </article>`)}
    </details>
    <div><div class="row"><strong>Shared report label</strong>
      <span class="badge">${human_ok == null ? 'Unlabelled' : label(human_ok)}</span></div>
      <p class="muted">Only the shared label affects calibration and the run export.
        Personal votes never change it automatically.</p>
    </div>
    ${!majority ? html`<p class="muted">${correct && correct === incorrect ?
      'Votes are tied. The shared label stays unchanged.' :
      'Publishing requires a majority with at least two matching votes.'}</p>` :
      outcome === human_ok ? html`<p class="muted">The shared label matches the majority.</p>` :
      canPublish ? html`<div><button class="btn" data-publish>Publish majority · ${label(outcome)}</button></div>` :
      html`<p class="muted">An editor or admin can publish the majority vote.</p>`}
    <p class="error" role="alert"></p>
  </section>`;
}

function detail(run, page, role, notesOpen) {
  const {selected:s, items, counts, matched, offset, limit, reviewer} = page;
  if (!s) return html`<div class="empty"><h2>${counts.eligible ? 'No matching cases' : 'No predictions to review'}</h2>
    ${counts.eligible ? html`<p>Try a different filter or search.</p>
      <button class="btn" data-clear>Show all cases</button>` :
      html`<p>All predictions in this run failed. Inspect the run for errors.</p>`}</div>`;
  const index = items.findIndex(row => row.id === s.id);
  const mine = s.reviews.find(r => r.mine);
  return html`<section class="padded stack review-detail" aria-label="Selected case">
    <div class="row"><h2 tabindex="-1">${s.id}</h2><div class="tools">
      <span class="muted">${offset+index+1} of ${matched}</span>
      <button class="btn" data-case="${items[index+1]?.id}" data-next="${offset+limit}"
        ${offset+index+1 >= matched ? 'disabled' : ''}>Next case →</button>
    </div></div>
    <div class="review-evidence"><h3>Input</h3>${evidence(s.input)}
      <div class="split"><div><h3>Reference</h3>${evidence(s.expected)}</div>
        <div><h3>Agent output</h3>${evidence(s.output)}</div></div>
    </div>
    ${s.call_details?.length ? html`<details class="review-evidence">
      <summary>Inspect calls without scores</summary>
      ${s.call_details.map((call,i) => html`<h3>${i+1}. ${call.name}</h3>${evidence(call.arguments)}`)}
    </details>` : ''}
    <div class="row"><small>Tool calls · ${s.calls}${s.expected_calls == null ? '' : ' · ' + s.expected_calls + ' expected'}</small>
      <a href="#traces?run=${run}&case=${s.id}">Inspect trace ↗</a></div>
    ${decision(reviewer, mine, role)}
    ${page.blind ? '' : verdicts(s, items[index], role, notesOpen)}
  </section>`;
}

const aliasKey = 'agent-eval.review.alias';
function lastAlias() {
  try { return sessionStorage.getItem(aliasKey) || ''; }
  catch { return ''; }
}

export function guardReview(signal, blind, dirty, leave) {
  const discard = () => !dirty() || confirm('Discard your unsaved vote or comment?');
  function canLeave(hash, sameTab) {
    if (blind() && /^#(?:runs|traces|analytics|ci|jobs|experiments)(?:[/?]|$)/.test(hash)) {
      return confirm('Leave blind review? Run results can reveal the judge’s verdict and reasoning.' +
        (sameTab && dirty() ? ' Your unsaved vote or comment will be discarded.' : ''));
    }
    return !sameTab || discard();
  }
  function guardLink(event) {
    const link = event.target.closest('a[href]');
    if (!link || event.defaultPrevented || link.download) return;
    if (event.type === 'auxclick' && event.button !== 1) return;
    const sameTab = event.type === 'click' && !event.metaKey && !event.ctrlKey &&
      !event.shiftKey && !event.altKey && !link.target;
    if (sameTab && window.navigation && link.pathname === location.pathname && link.hash) return;
    const target = link.hash || (link.pathname === location.pathname ? '#jobs' : '');
    if (!canLeave(target, sameTab)) event.preventDefault();
    else if (sameTab) leave();
  }
  for (const type of ['click','auxclick','contextmenu']) {
    document.addEventListener(type, guardLink, {capture:true, signal});
  }
  // Guard same-document navigation before Studio mounts the trace, including back/forward.
  if (window.navigation) {
    window.navigation.addEventListener('navigate', event => {
      if (event.cancelable && event.hashChange && !canLeave(new URL(event.destination.url).hash || '#jobs', true)) {
        event.preventDefault();
      }
    }, {signal});
  } else {
    window.addEventListener('hashchange', event => {
      if (discard()) return;
      event.stopImmediatePropagation();
      history.replaceState(history.state, '', event.oldURL);
    }, {capture:true, signal});
  }
  window.addEventListener('beforeunload', event => {
    if (!dirty() || document.documentElement.hasAttribute('data-session-ended')) return;
    event.preventDefault();
    event.returnValue = true;
  }, {signal});
  return discard;
}

export async function mount(root, {api, params, go, signal, notify, config}) {
  const runs = await api('runs');
  if (signal.aborted) return;
  const run = params.has('run') ? runs.find(r => r.id === params.get('run')) : runs[0];
  const assignments = config.role === 'viewer' ? '' : html`<a class="btn"
    href="#assignments${run && canEdit(config.role) ? '?run=' + encodeURIComponent(run.id) : ''}">Assignments</a>`;
  if (!run) {
    root.innerHTML = html`<div class="title-row"><h1>Review queue</h1>${assignments}</div>
      <section class="panel empty"><h2>${runs.length ? 'Run unavailable' : 'No runs yet'}</h2>
        <p>${runs.length ? 'Choose another run to review.' : 'Run an evaluation to start reviewing predictions.'}</p>
        <a class="btn primary" href="${runs.length ? '#review' : '#jobs'}">${runs.length ? 'Choose a run' : 'Open runs & jobs'}</a>
      </section>`;
    return;
  }
  const role = config.role || 'admin';
  const endpoint = 'review/' + encodeURIComponent(run.id);
  const $ = selector => root.querySelector(selector);
  const alias = config.user ? '' : lastAlias();
  const filter = filters.some(([id]) => id === params.get('filter')) ? params.get('filter') : 'all';
  const blind = role !== 'viewer' && params.get('mode') !== 'group';
  const initial = {
    alias, blind, filter:(filter === 'pending' && !alias && !config.user) ||
      (blind && ['unreviewed','disagreements'].includes(filter)) ? 'all' : filter,
    q:(params.get('q') || '').slice(0,96), offset:0, focus:params.get('case')
  };
  let busy = false, dirty = false, state, page;
  let guidance = '';

  async function load(next) {
    const query = new URLSearchParams({filter:next.filter, q:next.q, offset:next.offset});
    if (next.blind) query.set('blind','true');
    if (next.alias) query.set('reviewer',next.alias);
    if (next.focus) query.set('focus',next.focus);
    const data = await api(endpoint + '?' + query);
    if (signal.aborted) return;
    const focus = data.selected?.id;
    const same = focus && focus === page?.selected?.id;
    const notesOpen = same && $('.review-notes')?.open;
    const pairsOpen = $('.review-agreement')?.open;
    const scroll = $('.review-list')?.scrollTop || 0;
    state = {...next, offset:data.offset, focus};
    page = data;
    dirty = false;
    const link = new URLSearchParams({run:run.id});
    if (!state.blind) link.set('mode','group');
    if (state.filter !== 'all') link.set('filter',state.filter);
    if (state.q) link.set('q',state.q);
    if (focus) link.set('case',focus);
    history.replaceState(history.state,'','#review?' + link);
    if (state.alias) {
      try { sessionStorage.setItem(aliasKey,state.alias); }
      catch { /* Alias selection also works without storage. */ }
    }
    root.innerHTML = html`<div class="title-row"><h1>Review queue</h1>
      <div class="tools">${assignments}<button class="btn" data-refresh>Refresh</button>
        <a href="./#runs/${run.id}${focus ? '?case=' + focus : ''}">Open report ↗</a></div>
      </div>
      <div class="stack">
        <section class="panel padded review-controls" aria-label="Review settings">
          <label class="field">Run<select name="run">
            ${runs.map(r => html`<option value="${r.id}">${r.version} · ${r.id.slice(0,8)} · ${date(r.created_at)}</option>`)}
          </select></label>
          ${config.user ? html`<div>Signed in as <strong>${config.user}</strong></div>` :
            html`<form class="review-alias">
              <label class="field">Local reviewer<input name="alias" maxlength="64" required
                autocomplete="off" placeholder="Enter your alias" value="${state.alias}"></label>
              <button class="btn ${state.alias ? '' : 'primary'}">Use alias</button>
            </form>`}
          ${config.user ? '' : html`<small>Local aliases are shared. Anyone using the same alias can edit its reviews.</small>`}
          <div class="review-progress tools" aria-label="Run progress">
            ${role === 'viewer' ? '' : html`<label class="tools"><input type="checkbox" name="blind" ${state.blind ? 'checked' : ''}> Hide other reviews</label>`}
            ${progress(data,pairsOpen)}
            ${state.blind ? html`<small>Other pages can reveal judge decisions. Finish voting first.</small>` : ''}
          </div>
          ${run.judge_model || run.evaluator_id ? html`<small>Rate the answer against the reference. Tool checks are scored separately.</small>
            ${canEdit(role) ? html`<details class="review-kit">
              <summary>Independent review</summary>
              <p>Prepare one kit per run. Give each reviewer the same <b>review.html</b> after checking the inputs for sensitive data. Keep organizer.json and the ZIP private.</p>
              <label class="field">Review guidance (optional)
                <textarea maxlength="1000" name="guidance" rows="2" placeholder="State the acceptance criteria. Leave out scores and model names.">${guidance}</textarea>
              </label>
              <div class="tools">
                <button class="btn" data-kit>Download review kit</button>
                <a href="${projectLink('./validation.html')}">Compare answers ↗</a>
              </div>
            </details>` : ''}` : ''}
        </section>
        <p class="error review-error" role="alert"></p>
        <div class="panel review-layout">${queue(page,state.q)}${detail(run.id,page,role,notesOpen)}</div>
      </div>`;
    wire();
    const list = $('.review-list');
    const selected = $('[aria-pressed=true]');
    list.scrollTop = scroll;
    if (selected) {
      const top = selected.offsetTop;
      if (top < list.scrollTop || top + selected.offsetHeight > list.scrollTop + list.clientHeight) {
        list.scrollTop = top - list.clientHeight / 2 + selected.offsetHeight / 2;
      }
    }
  }

  const discard = guardReview(signal, () => state?.blind ?? blind, () => dirty, () => { dirty = false; });

  async function change(changes, write, error = $('.review-error')) {
    if (busy || (!write && !discard())) return;
    busy = root.inert = true;
    root.setAttribute('aria-busy','true');
    error.textContent = '';
    let saved = false;
    const priorCase = state.focus;
    try {
      if (write) {
        await write();
        if (signal.aborted) return;
        saved = true;
        dirty = false;
      }
      await load({...state,...changes});
      if (!signal.aborted && state.focus && priorCase !== state.focus) {
        const title = $('.review-detail h2');
        if (title.getBoundingClientRect().top < 0 || title.getBoundingClientRect().bottom > innerHeight) {
          title.scrollIntoView({block:'start'});
        }
      }
    } catch (issue) {
      if (!signal.aborted) {
        error.textContent = (saved ? 'Saved. Refresh to see the latest reviews. ' : '') + issue.message;
        error.scrollIntoView({block:'nearest'});
        if (saved) {
          if ($('.review-vote')) $('.review-vote').inert = true;
          if ($('[data-publish]')) $('[data-publish]').disabled = true;
        }
      }
    } finally {
      busy = root.inert = false;
      root.removeAttribute('aria-busy');
    }
  }

  function wire() {
    const runSelect = $('[name=run]'), filter = $('[name=filter]');
    const hide = $('[name=blind]');
    if (hide) hide.onchange = async () => {
      const blind = hide.checked;
      await change({blind, filter:'all'});
      if (hide.isConnected) hide.checked = state.blind;
    };
    runSelect.value = run.id;
    runSelect.onchange = () => {
      if (discard()) {
        dirty = false;
        go('review',{run:runSelect.value});
      }
      else runSelect.value = run.id;
    };
    $('[data-refresh]').onclick = () => change({});
    const kit = $('[data-kit]');
    if (kit) $('[name=guidance]').oninput = event => { guidance = event.target.value; };
    if (kit) kit.onclick = async () => {
      kit.disabled = true;
      try {
        await downloadReport('runs/' + encodeURIComponent(run.id) + '/blind-review','review-' + run.id + '.zip',{
          method:'POST', headers:{'Content-Type':'application/json'},
          body:JSON.stringify({guidance:guidance.trim()})
        });
      } catch (issue) { notify(issue.message); }
      finally { kit.disabled = false; }
    };
    if ($('.review-alias')) {
      const input = $('[name=alias]');
      input.oninput = () => {
        input.setCustomValidity('');
        const pending = input.value.trim() !== state.alias;
        $('.review-alias button').disabled = !pending;
        if ($('.review-vote')) $('.review-vote').inert = pending;
      };
      input.oninput();
      $('.review-alias').onsubmit = event => {
        event.preventDefault();
        const alias = input.value.trim();
        if (alias) change({alias, blind:true, filter:'all'});
        else {
          input.setCustomValidity('Enter a reviewer alias.');
          input.reportValidity();
        }
      };
    }
    filter.value = state.filter;
    filter.onchange = () => {
      const next = filter.value;
      filter.value = state.filter;
      change({filter:next,focus:null,offset:0});
    };
    $('[role=search]').onsubmit = event => {
      event.preventDefault();
      change({q:$('[name=q]').value.trim(),focus:null,offset:0});
    };
    for (const button of root.querySelectorAll('[data-offset]')) {
      button.onclick = () => change({offset:button.dataset.offset,focus:null});
    }
    for (const button of root.querySelectorAll('[data-case]')) {
      button.onclick = () => change(button.dataset.case ?
        {focus:button.dataset.case} : {focus:null,offset:button.dataset.next});
    }
    if ($('[data-clear]')) $('[data-clear]').onclick = () => change({filter:'all',q:'',offset:0});
    if (!page.selected) return;
    const {id, reviews, human_ok:previous} = page.selected;
    const {correct,incorrect} = page.items.find(row => row.id === id);
    const mine = reviews.find(r => r.mine);
    const form = $('.review-vote');
    const publish = $('[data-publish]');
    const path = endpoint + '/' + encodeURIComponent(id);
    if (form) {
      const {vote, comment} = form.elements;
      comment.value = mine?.comment || '';
      form.oninput = () => {
        dirty = vote.value !== String(mine?.human_ok ?? null) || comment.value.trim() !== (mine?.comment || '');
        form.querySelector('button').disabled = !dirty;
        if (publish) publish.disabled = dirty;
      };
      form.onsubmit = event => {
        event.preventDefault();
        if (!dirty) return;
        const body = {
          reviewer:state.alias || null, revision:mine?.revision ?? 0,
          human_ok:vote.value === 'null' ? null : vote.value === 'true',
          comment:comment.value
        };
        change({},async () => {
          await api(path,{method:'PUT',body});
          if (!signal.aborted) notify('Review saved · ' + id);
        },form.querySelector('[role=alert]'));
      };
    }
    if (publish) publish.onclick = () => {
      if (previous != null && !confirm('Replace the shared report label with ' + label(correct > incorrect) + '?')) return;
      change({},async () => {
        await api(path + '/publish',{body:{correct,incorrect,previous}});
        if (!signal.aborted) notify('Shared report label updated · ' + id);
      },$('.review-shared [role=alert]'));
    };
  }

  await load(initial);
  if (!signal.aborted && initial.focus && initial.focus !== state.focus) {
    $('.review-error').textContent = 'Requested case unavailable in this queue. Check the filter or open the run report.';
  }
}
