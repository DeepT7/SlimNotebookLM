import { escapeHtml } from './markdown.js';

const $ = (id) => document.getElementById(id);

let providerState = null;
let discoveredModels = [];
let discoverProviderId = '';
let discoverTypeFilter = 'all';

const TYPE_LABELS = { language: 'LLM', vision: 'VLM', embedding: 'Embedding' };
const typeLabel = (t) => TYPE_LABELS[t] || t || 'LLM';

export function formatModelLabel(ref) {
  const raw = String(ref || '');
  const sep = raw.indexOf('::');
  if (sep > 0) {
    const mid = raw.slice(sep + 2);
    return `${mid.split('/').pop() || mid} (${raw.slice(0, sep)})`;
  }
  return raw.split('/').pop() || raw;
}

function providerStateMeta(p) {
  const ready = !p.requires_api_key || p.has_api_key;
  const tip = !p.requires_api_key ? 'Local / No key required'
    : p.stored_api_key ? 'API key saved'
    : p.env_configured ? 'API key loaded from .env'
    : 'Missing API key';
  return { dot: ready ? 'ready' : 'missing', tip };
}

function fillSelect(select, items, selected, { allowEmpty = false, emptyLabel = 'None' } = {}) {
  if (!select) return;
  const seen = new Set();
  const opts = allowEmpty ? [`<option value="">${escapeHtml(emptyLabel)}</option>`] : [];
  for (const item of items) {
    if (item && !seen.has(item.ref)) {
      seen.add(item.ref);
      opts.push(`<option value="${escapeHtml(item.ref)}">${escapeHtml(formatModelLabel(item.ref))}</option>`);
    }
  }
  if (selected && !seen.has(selected)) {
    opts.push(`<option value="${escapeHtml(selected)}">${escapeHtml(formatModelLabel(selected))}</option>`);
  }
  select.innerHTML = opts.join('');
  select.value = selected || '';
}

function syncDiscoverFilterButtons() {
  document.querySelectorAll('.discover-filters .filter-pill').forEach((btn) => {
    const on = btn.dataset.discoverType === discoverTypeFilter;
    btn.classList.toggle('active', on);
    btn.setAttribute('aria-pressed', String(on));
  });
}

function renderDiscoverList() {
  const list = $('discoverList');
  if (!list) return;
  const q = ($('discoverFilter')?.value || '').trim().toLowerCase();
  const filtered = discoveredModels.filter(
    (m) => (!q || m.id.toLowerCase().includes(q)) && (discoverTypeFilter === 'all' || m.type === discoverTypeFilter),
  );
  if (!filtered.length) {
    list.innerHTML = '<div class="muted">No matching models.</div>';
    return;
  }
  list.innerHTML = filtered.map((m) =>
    `<div class="discover-item" data-model-id="${escapeHtml(m.id)}">` +
      `<label><input type="checkbox"${m._selected ? ' checked' : ''}>` +
      `<span class="discover-item-id" title="${escapeHtml(m.id)}">${escapeHtml(m.id)}</span>` +
      `${m.registered ? '<span class="badge ok">Added</span>' : ''}</label>` +
      `<span class="badge discover-type-badge">${escapeHtml(typeLabel(m.type))}</span>` +
    `</div>`,
  ).join('');
}

function renderProviderState(data) {
  providerState = data;
  const { presets = [], providers = [], models = [], defaults = {} } = data;
  const presetSel = $('provPreset');
  if (presetSel && !presetSel.options.length) {
    presetSel.innerHTML = presets.map((p) => `<option value="${escapeHtml(p.kind)}">${escapeHtml(p.name)}</option>`).join('');
  }

  $('providerList').innerHTML = providers.length ? providers.map((p) => {
    const meta = providerStateMeta(p);
    return `<div class="provider-row" data-pid="${escapeHtml(p.id)}"><div class="provider-info">` +
      `<div class="provider-title-row"><span class="provider-name">${escapeHtml(p.name)}</span><span class="status-dot ${meta.dot}" title="${escapeHtml(meta.tip)}" aria-label="${escapeHtml(meta.tip)}"></span></div>` +
      `<div class="provider-url" title="${escapeHtml(p.base_url)}">${escapeHtml(p.base_url)}</div></div>` +
      `<div class="provider-actions">` +
        `<button type="button" class="ghost small" data-prov-action="discover">Discover</button>` +
        `<button type="button" class="ghost small" data-prov-action="edit">Edit</button>` +
        (providers.length > 1 ? `<button type="button" class="ghost danger small" data-prov-action="delete">Delete</button>` : '') +
      `</div></div>`;
  }).join('') : 'No providers configured.';

  if ($('registeredModelsCount')) {
    $('registeredModelsCount').textContent = `(${models.length})`;
  }
  $('registeredModelsList').innerHTML = models.length ? models.map((m) =>
    `<span class="model-chip" title="${escapeHtml(m.ref)}"><span>${escapeHtml(formatModelLabel(m.ref))}</span>` +
      `<span class="model-chip-type">${escapeHtml(typeLabel(m.type))}</span>` +
      `<button type="button" class="model-chip-del" data-del-model="${escapeHtml(m.ref)}" aria-label="Remove model">×</button></span>`,
  ).join('') : 'No models registered yet.';

  const lang = models.filter((m) => m.type === 'language' || m.type === 'vision');
  const visionList = models.filter((m) => m.type === 'vision');
  const embList = models.filter((m) => m.type === 'embedding');
  const vision = visionList.length ? visionList : lang;
  const emb = embList.length ? embList : models;
  const gen = defaults.generation || [];
  fillSelect($('defGenPrimary'), lang, gen[0] || '');
  fillSelect($('defGenFallback'), lang, gen[1] || '', { allowEmpty: true });
  fillSelect($('defUtility'), lang, (defaults.utility || [])[0] || '');
  fillSelect($('defVision'), vision, (defaults.vision || [])[0] || '');
  fillSelect($('defEmbedding'), emb, defaults.embedding || '');

  const dimText = data.embedding_dim ? `${data.embedding_dim}d` : 'auto-detect on sync';
  $('embCollectionHint').textContent =
    `Active Qdrant collection: ${data.active_collection || 'docs_local'} (${dimText}). Switching embedding models uses a separate collection so existing indexes stay intact.`;
}

function openProviderForm(existing = null) {
  $('providerFormWrap').hidden = false;
  $('provTestMsg').textContent = '';
  $('provTestMsg').className = 'muted test-msg';
  $('provApiKey').value = '';
  $('provEditId').value = existing?.id || '';
  $('provPreset').disabled = Boolean(existing);
  if (existing) {
    $('providerFormTitle').textContent = `Edit ${existing.name}`;
    $('provPreset').value = existing.kind || 'custom';
    $('provName').value = existing.name || '';
    $('provBaseUrl').value = existing.base_url || '';
  } else {
    $('providerFormTitle').textContent = 'Add provider';
    $('provPreset').value = 'ollama';
    const preset = (providerState?.presets || []).find((p) => p.kind === 'ollama');
    $('provName').value = preset?.name || 'Ollama (Local)';
    $('provBaseUrl').value = preset?.base_url || 'http://localhost:11434/v1';
  }
}

export async function loadProviders(api) {
  const data = await api('/api/providers');
  renderProviderState(data);
  return data;
}

export function initProvidersUI({ api, run, status, loadModels, syncIndex }) {
  document.querySelectorAll('.modal-tab').forEach((tab) => {
    tab.addEventListener('click', () => {
      const name = tab.dataset.tab;
      document.querySelectorAll('.modal-tab').forEach((b) => {
        b.classList.toggle('active', b.dataset.tab === name);
        b.setAttribute('aria-selected', String(b.dataset.tab === name));
      });
      $('tabModels').hidden = name !== 'models';
      $('tabStorage').hidden = name !== 'storage';
    });
  });

  $('btnShowAddProvider')?.addEventListener('click', () => openProviderForm(null));
  $('btnCancelProvider')?.addEventListener('click', () => { $('providerFormWrap').hidden = true; });
  $('provPreset')?.addEventListener('change', (e) => {
    if ($('provEditId').value) return;
    const p = (providerState?.presets || []).find((x) => x.kind === e.target.value);
    if (p) { $('provName').value = p.name; $('provBaseUrl').value = p.base_url; }
  });

  $('btnTestProvider')?.addEventListener('click', async (e) => {
    const msg = $('provTestMsg');
    msg.textContent = 'Testing…';
    msg.className = 'muted test-msg';
    await run(e.currentTarget, '', async () => {
      const r = await api('/api/providers/test', {
        method: 'POST',
        body: {
          provider_id: $('provEditId').value || null,
          kind: $('provPreset').value,
          base_url: $('provBaseUrl').value.trim(),
          api_key: $('provApiKey').value.trim(),
        },
      });
      msg.textContent = r.ok ? `Connected (${r.models_count} models)` : (r.error || 'Connection failed');
      msg.className = `test-msg ${r.ok ? 'ok' : 'err'}`;
    });
  });

  $('btnSaveProvider')?.addEventListener('click', (e) => run(e.currentTarget, 'Provider saved', async () => {
    const data = await api('/api/providers', {
      method: 'POST',
      body: {
        id: $('provEditId').value || null,
        kind: $('provPreset').value,
        name: $('provName').value.trim(),
        base_url: $('provBaseUrl').value.trim(),
        api_key: $('provApiKey').value.trim() || null,
      },
    });
    $('providerFormWrap').hidden = true;
    renderProviderState(data);
  }));

  $('providerList')?.addEventListener('click', async (e) => {
    const btn = e.target.closest('button[data-prov-action]');
    const pid = btn?.closest('.provider-row')?.dataset.pid;
    if (!btn || !pid) return;
    const action = btn.dataset.provAction;
    if (action === 'edit') {
      const existing = (providerState?.providers || []).find((p) => p.id === pid);
      if (existing) openProviderForm(existing);
    } else if (action === 'discover') {
      await run(btn, '', async () => {
        const r = await api(`/api/providers/${encodeURIComponent(pid)}/discover`, { method: 'POST', body: {} });
        discoveredModels = (r.models || []).map((m) => ({
          ...m,
          _selected: Boolean(m.registered),
        }));
        discoverProviderId = pid;
        discoverTypeFilter = 'all';
        syncDiscoverFilterButtons();
        $('discoverTitle').textContent = `Discover models (${pid})`;
        $('discoverFilter').value = '';
        $('discoverWrap').hidden = false;
        renderDiscoverList();
      });
    } else if (action === 'delete' && confirm(`Delete provider "${pid}" and its registered models?`)) {
      await run(btn, 'Provider deleted', async () => {
        renderProviderState(await api(`/api/providers/${encodeURIComponent(pid)}`, { method: 'DELETE' }));
        await loadModels();
      });
    }
  });

  $('btnCloseDiscover')?.addEventListener('click', () => { $('discoverWrap').hidden = true; });
  $('discoverFilter')?.addEventListener('input', renderDiscoverList);
  document.querySelector('.discover-filters')?.addEventListener('click', (e) => {
    const btn = e.target.closest('button[data-discover-type]');
    if (!btn) return;
    discoverTypeFilter = btn.dataset.discoverType || 'all';
    syncDiscoverFilterButtons();
    renderDiscoverList();
  });
  $('discoverList')?.addEventListener('change', (e) => {
    if (!e.target.matches('input[type="checkbox"]')) return;
    const row = e.target.closest('.discover-item');
    const item = row && discoveredModels.find((m) => m.id === row.dataset.modelId);
    if (item) item._selected = e.target.checked;
  });
  $('btnAddDiscovered')?.addEventListener('click', (e) => run(e.currentTarget, '', async () => {
    const toAdd = discoveredModels
      .filter((m) => m._selected && !m.registered)
      .map((m) => ({
        provider_id: discoverProviderId,
        model: m.id,
        type: m.type || 'language',
        context_window: m.context_window || null,
      }));
    const toRemove = discoveredModels.filter((m) => !m._selected && m.registered);
    if (!toAdd.length && !toRemove.length) {
      status('No changes to apply');
      $('discoverWrap').hidden = true;
      return;
    }
    let latest = null;
    if (toAdd.length) {
      latest = await api('/api/providers/models', { method: 'POST', body: { models: toAdd } });
    }
    for (const m of toRemove) {
      latest = await api('/api/providers/models?ref=' + encodeURIComponent(m.ref), { method: 'DELETE' });
    }
    if (latest) renderProviderState(latest);
    await loadModels();
    status('Models updated');
    $('discoverWrap').hidden = true;
  }));

  $('registeredModelsList')?.addEventListener('click', (e) => {
    const btn = e.target.closest('button[data-del-model]');
    if (!btn) return;
    run(btn, 'Model removed', async () => {
      renderProviderState(await api('/api/providers/models?ref=' + encodeURIComponent(btn.dataset.delModel), { method: 'DELETE' }));
      await loadModels();
    });
  });

  $('btnSaveDefaults')?.addEventListener('click', (e) => run(e.currentTarget, 'Defaults saved', async () => {
    const gen = [$('defGenPrimary').value, $('defGenFallback').value].filter((v, i, a) => v && a.indexOf(v) === i);
    const data = await api('/api/providers/defaults', {
      method: 'POST',
      body: {
        generation: gen,
        utility: $('defUtility').value ? [$('defUtility').value] : [],
        vision: $('defVision').value ? [$('defVision').value] : [],
        embedding: $('defEmbedding').value || '',
      },
    });
    renderProviderState(data);
    $('syncNeededBanner').hidden = !data.needs_sync;
    await loadModels();
  }));

  $('btnSyncAfterEmb')?.addEventListener('click', async () => {
    $('syncNeededBanner').hidden = true;
    $('settingsModal').hidden = true;
    await syncIndex($('btnSync'));
  });
}
