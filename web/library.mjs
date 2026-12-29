import { readEpisodes } from './episodes.mjs';
import { html } from './ui.mjs';

function openDatabase() {
  return new Promise((resolve, reject) => {
    const request = indexedDB.open('agent-eval-sessions', 1);
    request.onupgradeneeded = () => {
      const store = request.result.createObjectStore('snapshots', {autoIncrement:true});
      store.createIndex('name', 'key', {unique:true});
      store.createIndex('summary', ['saved', 'name', 'count']);
    };
    request.onerror = () => reject(request.error);
    request.onsuccess = () => resolve(request.result);
  });
}

async function transaction(mode, action) {
  const db = await openDatabase();
  try {
    return await new Promise((resolve, reject) => {
      const tx = db.transaction('snapshots', mode);
      const request = action(tx.objectStore('snapshots'));
      tx.oncomplete = () => resolve(request?.result);
      tx.onabort = () => reject(tx.error);
    });
  } finally {
    db.close();
  }
}

async function list() {
  const entries = [];
  await transaction('readonly', store => {
    // Listing a large experiment should not read its traces into memory.
    const cursor = store.index('summary').openKeyCursor(null, 'prev');
    cursor.onsuccess = () => {
      const item = cursor.result;
      if (!item) return;
      const [saved, name, count] = item.key;
      entries.push({id:item.primaryKey, name, saved, count});
      item.continue();
    };
  });
  return entries;
}

export function setupLibrary(current, load) {
  const dialog = document.createElement('dialog');
  dialog.className = 'library';
  dialog.setAttribute('aria-labelledby', 'library-title');
  dialog.innerHTML = html`
    <div class="row"><h2 id="library-title">Session library</h2>
      <button class="btn" type="button" id="dismiss">Close</button></div>
    <p class="muted" id="privacy"></p>`;
  document.body.append(dialog);
  const find = id => dialog.querySelector('#' + id);
  find('dismiss').onclick = () => dialog.close();
  const button = document.getElementById('library');
  button.setAttribute('aria-haspopup','dialog');

  if (!['localhost', '127.0.0.1'].includes(location.hostname)) {
    find('privacy').textContent = 'Saving is available only on localhost or 127.0.0.1. Use JSONL to download this selection and import it again later.';
    button.onclick = () => dialog.showModal();
    return;
  }

  find('privacy').textContent = 'Snapshots stay in this browser. Other pages on ' + location.origin +
    ' can read them. Clearing site data removes them. Keep a JSONL backup.';
  dialog.insertAdjacentHTML('beforeend', html`
    <form>
      <label>Snapshot name<input required maxlength="100" autocomplete="off" placeholder="e.g. Review policy v2"></label>
      <button class="btn primary" type="submit">Save snapshot</button>
    </form>
    <p id="feedback" aria-live="polite"></p>
    <h3>Saved snapshots</h3>
    <div id="snapshots"></div>`);
  const form = dialog.querySelector('form');
  const input = form.querySelector('input');
  const output = find('feedback');
  const snapshots = find('snapshots');

  async function run(action) {
    if (dialog.hasAttribute('aria-busy')) return;
    dialog.setAttribute('aria-busy', 'true');
    output.className = 'muted';
    output.textContent = '';
    try {
      await action();
    } catch (error) {
      output.className = 'error';
      if (error?.name === 'ConstraintError') {
        output.textContent = 'This name is in use. Choose another name.';
        input.select();
      } else if (error?.name === 'QuotaExceededError') {
        output.textContent = 'Not enough browser storage. Export a JSONL backup or remove a snapshot.';
      } else {
        output.textContent = 'Could not access this snapshot. Check browser storage or reload the library.';
      }
    } finally {
      dialog.removeAttribute('aria-busy');
    }
  }

  async function refresh() {
    const entries = await list();
    snapshots.innerHTML = entries.length ? html`${entries.map(item => html`
      <div class="row">
        <div><strong>${item.name}</strong>
          <small>${item.count} ${item.count === 1 ? 'session' : 'sessions'} · ${new Date(item.saved).toLocaleString()}</small>
        </div>
        <div class="tools">
          <button class="btn" data-open="${item.id}">Open</button>
          <button class="btn" data-delete="${item.id}">Delete</button>
        </div>
      </div>`)}` : html`<p class="muted">No saved snapshots yet.</p>`;
    snapshots.onclick = event => {
      const {open, delete:remove} = event.target.dataset;
      const entry = entries.find(item => item.id === Number(open || remove));
      if (!entry) return;
      run(async () => {
        if (open) {
          const saved = await transaction('readonly', store => store.get(entry.id));
          if (!saved) {
            await refresh();
            output.textContent = 'The snapshot was removed in another tab.';
            return;
          }
          load(readEpisodes(saved.data), entry.name);
          dialog.close();
        } else if (confirm('Delete “' + entry.name + '” from this browser?')) {
          await transaction('readwrite', store => store.delete(entry.id));
          await refresh();
          output.textContent = 'Snapshot deleted.';
        }
      });
    };
  }

  form.onsubmit = event => {
    event.preventDefault();
    const name = input.value.trim();
    if (!name) {
      input.focus();
      output.textContent = 'Enter a snapshot name.';
      return;
    }
    run(async () => {
      const rows = current();
      const entry = {name, key:name.normalize().toLowerCase(), saved:Date.now(),
        count:rows.length, data:JSON.stringify(rows)};
      await transaction('readwrite', store => store.add(entry));
      form.reset();
      await refresh();
      output.textContent = 'Snapshot saved.';
    });
  };
  button.onclick = () => {
    form.reset();
    snapshots.replaceChildren();
    dialog.showModal();
    input.focus();
    run(async () => {
      await refresh();
      output.textContent = 'Save all loaded sessions, including filtered rows.';
    });
  };
}
