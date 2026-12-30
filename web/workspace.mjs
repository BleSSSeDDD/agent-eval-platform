import {signOut, switchProject} from './access.mjs';

const roles = ['viewer', 'reviewer', 'editor', 'admin'];

export async function mount(root, {api, html, notify, signal, config}) {
  const {project, role, user} = config;
  const manage = user && role === 'admin';
  const [account, activity, people] = await Promise.all([
    api('workspace'), role === 'reviewer' ? null : api('workspace/activity'), manage ? api('workspace/members') : null
  ]);
  if (signal.aborted) return;
  const projects = account.projects;
  const $ = selector => root.querySelector(selector);
  const title = role => role[0].toUpperCase() + role.slice(1);
  const options = role => roles.map(value =>
    html`<option value="${value}" ${value === role ? 'selected' : ''}>${title(value)}</option>`);
  root.innerHTML = html`<div class="title-row">
    <div><h1>Workspace</h1><p class="muted">${user ? 'Signed in as ' + user : 'Local access'} · ${title(role)}</p></div>
    ${user ? html`<button class="btn" data-logout>Sign out</button>` : ''}
  </div>
  <div class="stack workspace-view">
    <section class="panel padded stack" aria-label="Projects">
      <div class="row"><h2>Projects</h2><span class="badge">${projects.length}</span></div>
      <div class="project-list">${projects.map(p => html`
        <button class="project-item" data-id="${p.id}" aria-current="${p.id === project.id}" ${p.id === project.id ? 'disabled' : ''}>
          <span><strong>${p.name}</strong><small>${title(p.role)}</small></span>
          <span>${p.id === project.id ? 'Current' : 'Switch →'}</span>
        </button>`)}</div>
      ${account.can_create ? html`<form class="tools" id="create-project">
        <label class="field">Project name<input name="name" required maxlength="80" placeholder="New project"></label>
        <button class="btn primary">Create project</button>
        <span class="error" role="alert"></span>
      </form>` : ''}
    </section>
    ${manage ? html`<section class="panel padded stack" aria-label="Members"></section>` : ''}
    ${activity ? html`<section class="panel padded stack" aria-label="Recent activity">
      <div class="row"><h2>Recent activity</h2><button class="btn" data-refresh>Refresh</button></div>
      <div id="events"></div>
    </section>` : html`<a href="#assignments">Open my assignments</a>`}
  </div>`;
  function events(rows) {
    $('#events').innerHTML = rows.length ? html`<div class="scroll"><table>
      <thead><tr><th>When</th><th>User</th><th>Action</th><th>Target</th></tr></thead>
      <tbody>${rows.map(r => html`<tr>
        <td><time datetime="${r.at}">${new Date(r.at).toLocaleString('en-GB')}</time></td>
        <td>${r.user}</td><td>${r.action}</td><td>${r.target || '—'}</td>
      </tr>`)}</tbody></table></div>` : html`<p class="muted">No activity in this project.</p>`;
  }
  async function run(button, task, error) {
    if (error) error.textContent = '';
    button.disabled = true;
    try {
      await task();
    } catch (issue) {
      if (signal.aborted) return;
      if (error) error.textContent = issue.message;
      else notify(issue.message);
    } finally {
      button.disabled = false;
    }
  }
  async function refresh() {
    const rows = await api('workspace/activity');
    if (!signal.aborted) events(rows);
  }
  if (activity) {
    events(activity);
    $('[data-refresh]').onclick = e => run(e.currentTarget, refresh);
  }
  if (user) $('[data-logout]').onclick = e => run(e.currentTarget, signOut);
  for (const button of root.querySelectorAll('.project-item:not(:disabled)')) {
    button.onclick = () => switchProject(button.dataset.id);
  }
  if (account.can_create) {
    const form = $('#create-project');
    form.onsubmit = event => {
      event.preventDefault();
      run(form.querySelector('button'), async () => {
        const name = form.elements.name.value.trim();
        const saved = await api('workspace/projects', {body:{name}});
        if (!signal.aborted) switchProject(saved.id);
      },form.querySelector('[role=alert]'));
    };
  }

  function membersPanel({members, users}, removedReviewer) {
    const panel = $('[aria-label=Members]');
    const available = users.filter(name => !members.some(row => row.user === name));
    panel.innerHTML = html`<h2>Members of ${project.name}</h2>
      <p class="muted">Reviewers see only their own assignments. Viewers inspect reports. Editors run experiments and publish labels. Admins manage members.</p>
      ${removedReviewer ? html`<p role="status">${removedReviewer} can no longer finish previous assignments.
        <a href="#assignments">Reassign remaining cards</a></p>` : ''}
      <div class="stack">${members.map(row => {
        const fixed = row.user === user || row.owner;
        return html`<div class="member-row" data-user="${row.user}">
          <strong>${row.user}${row.user === user ? ' (you)' : ''}</strong>
          ${fixed ? html`<span>${row.owner ? 'Owner' : title(row.role)}</span>` : html`<div class="tools">
            ${users.includes(row.user) ? html`
              <select aria-label="${row.user} role">${options(row.role)}</select>
              <button class="btn" data-save disabled>Save</button>` : html`<span>Inactive</span>`}
            <button class="btn" data-remove>Remove</button>
          </div>`}
        </div>`;
      })}</div>
      ${available.length ? html`<form class="tools">
        <label class="field">Account<select name="user">${available.map(name => html`<option>${name}</option>`)}</select></label>
        <label class="field">Role<select name="role">${options('viewer')}</select></label>
        <button class="btn primary">Add member</button>
      </form>` : ''}
      <span class="error" role="alert"></span>`;
    function change(button, name, role) {
      if (button.disabled) return;
      const leaving = members.some(row => row.user === name && row.role === 'reviewer') && role !== 'reviewer';
      const warning = role ? 'Give ' + name + ' access to reports in ' + project.name + '?' :
        'Remove ' + name + ' from ' + project.name + '?';
      if ((!role || leaving) && !confirm(warning + (leaving ?
        ' They will permanently lose access to unfinished assignments, even if you restore their role. Saved votes remain. Reassign the remaining cards to another reviewer.' : ''))) return;
      const options = role ? {method:'PUT',body:{role}} : {method:'DELETE'};
      // Each response replaces the whole list. Keep writes in order across rows.
      const controls = panel.querySelectorAll('button:enabled, select:enabled');
      for (const control of controls) control.disabled = true;
      run(button,async () => {
        const result = await api('workspace/members/' + encodeURIComponent(name), options);
        if (!signal.aborted) {
          membersPanel(result, leaving ? name : null);
          await refresh();
        }
      },panel.querySelector('[role=alert]')).finally(() => {
        for (const control of controls) control.disabled = false;
      });
    }
    const form = panel.querySelector('form');
    if (form) form.onsubmit = e => {
      e.preventDefault();
      change(form.querySelector('button'), form.elements.user.value, form.elements.role.value);
    };
    for (const row of panel.querySelectorAll('[data-user]')) {
      const name = row.dataset.user;
      const save = row.querySelector('[data-save]');
      const remove = row.querySelector('[data-remove]');
      if (save) {
        const select = row.querySelector('select');
        const original = select.value;
        select.onchange = () => { save.disabled = select.value === original; };
        save.onclick = () => change(save,name,select.value);
      }
      if (remove) remove.onclick = () => change(remove,name);
    }
  }
  if (manage) membersPanel(people);
}
