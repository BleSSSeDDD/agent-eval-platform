import {html, message} from './ui.mjs';

const selection = 'agent-eval.project';
let account, current, channel;

function reset(preserveLink = false) {
  document.documentElement.dataset.sessionEnded = '';
  document.body.replaceChildren();
  sessionStorage.removeItem(selection);
  if (!preserveLink) history.replaceState(null, '', location.pathname);
  location.reload();
}

export function projectLink(path, id = current?.id) {
  return id ? path + '?project=' + encodeURIComponent(id) : path;
}

function selectedProject() {
  const requested = new URLSearchParams(location.search).getAll('project');
  // An empty or ambiguous URL must not silently open Default.
  if (requested.length) return requested.length === 1 ? requested[0] : '';
  try { return sessionStorage.getItem(selection); }
  catch { return null; }
}

// The session explorer has no API access. Pass through the project without loading the account.
export function projectLinks(id = selectedProject()) {
  if (id == null || document.documentElement.hasAttribute('data-demo')) return;
  const url = new URL(location.href);
  url.searchParams.set('project', id);
  history.replaceState(history.state, '', url);
  const pages = 'a[href^="./#"],a[href^="./studio.html"],a[href^="./research.html"],a[href^="./validation.html"]';
  function apply(link) {
    if (!link) return;
    const target = new URL(link.href);
    if (target.searchParams.has('project')) return;
    target.searchParams.set('project', id);
    link.href = target;
  }
  for (const link of document.querySelectorAll(pages)) apply(link);
  // Reports and Studio also render links after loading data.
  for (const type of ['pointerdown', 'contextmenu', 'click']) {
    document.addEventListener(type, event => apply(event.target.closest(pages)), true);
  }
}

export const canEdit = role => !role || role === 'admin' || role === 'editor';

export function projectSession() {
  if (!current) return null;
  return {user:account.user,team:account.team,...current};
}

export async function fetchApi(path, options = {}) {
  const headers = new Headers(options.headers);
  if (current) headers.set('X-Eval-Project', current.id);
  if (account?.user) headers.set('X-Eval-User', account.user);
  const response = await fetch('./api/' + path.replace(/^\//,''), {cache:'no-store', ...options, headers});
  if (response.status === 401 && current) {
    // Drop stale views after expiry or an account change in another tab.
    reset();
    throw Error('Session changed. Sign in again.');
  }
  return response;
}

async function session(path, body) {
  const response = await fetch('./api/workspace' + path, {
    method:body ? 'POST' : 'GET', cache:'no-store',
    headers:{
      ...(body ? {'Content-Type':'application/json'} : {}),
      ...(path === '/logout' && account?.user ? {'X-Eval-User':account.user} : {})
    },
    body:body ? JSON.stringify(body) : undefined
  });
  const result = await response.json();
  if (response.status === 401 && path === '/logout') reset();
  if (!response.ok) throw Error(message(result.detail));
  return result;
}

export async function downloadReport(path, filename, options) {
  const response = await fetchApi(path,options);
  if (!response.ok) {
    const data = await response.json().catch(() => null);
    throw Error(message(data?.detail || 'Could not download report.'));
  }
  const link = document.createElement('a');
  link.href = URL.createObjectURL(await response.blob());
  link.download = filename;
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 5000);
}

export function switchProject(id) {
  sessionStorage.setItem(selection, id);
  history.replaceState(null, '', projectLink('./studio.html', id) + '#workspace');
  location.reload();
}

export async function signOut() {
  await session('/logout', {});
  channel?.postMessage('changed');
  reset();
}

function login(main) {
  main.innerHTML = html`<form class="panel sign-in">
    <h1>Sign in</h1>
    <p class="muted">Use your Agent Eval account and access token.</p>
    <label>Username<input name="user" autocomplete="username" required maxlength="48" spellcheck="false"></label>
    <label>Access token<input name="token" autocomplete="current-password" type="password" required></label>
    <div role="alert" class="error"></div>
    <button class="btn primary">Sign in</button>
  </form>`;
  const form = main.querySelector('form');
  form.onsubmit = async event => {
    event.preventDefault();
    const button = form.querySelector('button');
    const error = form.querySelector('[role=alert]');
    button.disabled = true;
    error.textContent = '';
    try {
      const {user,token} = form.elements;
      await session('/login', {user:user.value.trim(), token:token.value});
      channel?.postMessage('changed');
      reset(true);
    } catch (issue) {
      form.elements.token.value = '';
      form.elements.token.focus();
      error.textContent = issue.message;
      button.disabled = false;
    }
  };
}

export async function connect(main) {
  if (document.documentElement.hasAttribute('data-demo')) return true;
  try {
    account = await session('');
    if (account.team) {
      channel = new BroadcastChannel('agent-eval.session');
      channel.onmessage = () => reset();
      document.addEventListener('visibilitychange', async () => {
        if (document.hidden) return;
        const latest = await session('').catch(() => null);
        const role = latest?.projects.find(p => p.id === current?.id)?.role;
        if (latest?.user !== account.user || role !== current?.role) reset();
      });
    }
    if (!account.authenticated) {
      login(main);
      return false;
    }
    const selected = selectedProject();
    current = selected == null ? account.projects[0] : account.projects.find(item => item.id === selected);
    if (selected != null && !current) {
      if (!new URLSearchParams(location.search).has('project')) sessionStorage.removeItem(selection);
      main.innerHTML = html`<section class="panel sign-in"><h1>Project unavailable</h1>
        <p>Check your project membership or open a different project.</p>
        <a class="btn" href="./studio.html#workspace">Open workspace</a></section>`;
      return false;
    }
    if (!current) {
      main.innerHTML = html`<section class="panel sign-in"><h1>No projects yet</h1>
        <p>Ask a project admin to add ${account.user} to a project.</p>
        <button class="btn">Sign out</button><p class="error" role="alert"></p></section>`;
      main.querySelector('button').onclick = () => signOut().catch(error => {
        main.querySelector('[role=alert]').textContent = error.message;
      });
      return false;
    }
    sessionStorage.setItem(selection, current.id);
    if (current.role === 'reviewer' && main.id !== 'workspace') {
      location.replace(projectLink('./studio.html') + '#assignments');
      return false;
    }
    document.querySelector('#environment').innerHTML = html`
      <a class="project" href="./studio.html#workspace" title="${current.name} · Manage projects">
        <span class="status">${current.name}</span>${account.team ? html`<span class="user">· ${account.user}</span>` : ''}
      </a>${current.role === 'reviewer' ? '' : html`<a href="./docs">API docs ↗</a>`}`;
    projectLinks(current.id);
    // A cached document can still contain the last user's project.
    window.addEventListener('pageshow', event => { if (event.persisted) location.reload(); });
    return true;
  } catch (error) {
    main.innerHTML = html`<section class="panel sign-in"><h1>Workspace unavailable</h1>
      <p role="alert">${error.message}</p><button class="btn">Retry</button></section>`;
    main.querySelector('button').onclick = () => location.reload();
    return false;
  } finally {
    main.setAttribute('aria-busy','false');
  }
}
