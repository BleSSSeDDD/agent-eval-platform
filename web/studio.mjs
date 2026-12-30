import {html, message} from './ui.mjs';
import {canEdit, connect, fetchApi, projectSession} from './access.mjs';

const demo = document.documentElement.hasAttribute('data-demo');
let sections = demo ? [
  ['Explore', [['analytics','Analytics'],['traces','Traces'],['assignments','Review assignments']]]
] : [
  ['Build', [['jobs','Runs & jobs'],['evaluators','Evaluators'],['experiments','Experiments']]],
  ['Inspect', [['analytics','Analytics'],['traces','Traces'],['review','Review queue']]],
  ['Manage', [['ci','Quality gates'],['workspace','Workspace']]]
];
const pages = new Map(sections.flatMap(([,items]) => items));
if (!demo) pages.set('assignments', 'Review assignments');
const nav = document.getElementById('sections');
const main = document.getElementById('workspace');
const status = document.getElementById('notice');
let clock, active;

function notify(text) {
  clearTimeout(clock);
  status.textContent = text;
  status.hidden = !text;
  clock = setTimeout(() => { status.hidden = true; }, 5400);
}

async function request(path, options, signal) {
  if (demo) {
    const {preview} = await import('./preview.mjs');
    return preview(path);
  }
  const {body, method, headers, raw, ...other} = options;
  const response = await fetchApi(path, {
    signal, ...other, method:method || (body === undefined ? 'GET' : 'POST'),
    headers: {...(body === undefined ? {} : {'Content-Type':'application/json'}), ...headers},
    body: body === undefined ? undefined : JSON.stringify(body)
  });
  if (raw && response.ok) return response.text();
  const result = await response.json().catch(() => null);
  if (!response.ok) {
    throw Object.assign(new Error(message(result?.detail || response.statusText)), {status: response.status});
  }
  return result;
}

function go(id, parameters = {}) {
  const query = new URLSearchParams(parameters).toString();
  const next = '#' + id + (query ? '?' + query : '');
  if (next === location.hash) route();
  else location.hash = next;
}

async function route() {
  active?.abort();
  const controller = active = new AbortController();
  const {signal} = controller;
  const blind = projectSession()?.role === 'reviewer';
  if (blind && !/^#(?:assignments|workspace)(?:\?|$)/.test(location.hash)) {
    history.replaceState(null,'','#assignments');
  }
  const [id, raw] = (location.hash.slice(1) || (demo ? 'analytics' : 'jobs')).split('?');
  const params = new URLSearchParams(raw);
  const title = pages.get(id);
  const section = id === 'assignments' && !demo && !blind ? 'review' : id;
  document.title = (title || 'Unknown page') + ' · Agent Eval';
  nav.innerHTML = html`${sections.map(([group,items]) => html`<section><h2>${group}</h2>
    ${items.map(([page,text]) => html`<a href="#${page}" aria-current="${page === section ? 'page' : 'false'}">${text}</a>`)}
    </section>`)}`;
  if (matchMedia('(max-width:980px)').matches) {
    nav.querySelector('[aria-current=page]')?.scrollIntoView({block:'nearest',inline:'nearest'});
  }
  const root = document.createElement('div');
  root.className = 'view';
  main.replaceChildren(root);
  main.setAttribute('aria-busy','true');
  const api = (path,options = {}) => request(path,options,signal);
  try {
    if (!title) throw Error('This page does not exist.');
    const [page,config] = await Promise.all([import('./' + id + '.mjs'), api('config')]);
    if (signal.aborted) return;
    if (!demo && config.role !== projectSession().role) {
      location.reload();
      return;
    }
    if (!canEdit(config.role) && ['experiments','evaluators','jobs'].includes(id)) {
      root.classList.add('read-only');
      root.addEventListener('submit', event => {
        event.preventDefault();
        event.stopImmediatePropagation();
        notify('An editor role is required for this action.');
      }, true);
    }
    await page.mount(root,{api,html,notify,signal,go,params,config});
    if (root.classList.contains('read-only')) {
      const notice = document.createElement('p');
      notice.className = 'note';
      notice.textContent = 'Read-only access. Editors can configure and run evaluations.';
      root.querySelector('.title-row')?.after(notice);
      root.querySelectorAll('form :is(input,textarea,button,select)').forEach(el => { el.disabled = true; });
    }
  } catch (error) {
    if (!signal.aborted) {
      root.innerHTML = html`<div class="title-row"><h1>${title || 'Studio'}</h1></div>
        <section class="panel padded stack" role="alert">
          <p>${error.message}</p><div class="tools"><button class="btn">Retry</button><a href="./#runs">Open runs</a></div>
        </section>`;
      root.querySelector('button').onclick = route;
    }
  } finally {
    if (!signal.aborted) main.setAttribute('aria-busy','false');
  }
}
if (await connect(main)) {
  if (projectSession()?.role === 'reviewer') {
    sections = [['Review', [['assignments','My assignments'],['workspace','Workspace']]]];
    document.querySelector('.topbar .nav').remove();
    document.querySelector('.brand').href = '#assignments';
  }
  window.addEventListener('hashchange',route);
  route();
}
