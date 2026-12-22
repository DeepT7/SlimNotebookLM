import { useCallback, useEffect, useMemo, useState } from 'react';
import { api, errMsg, formatModelLabel, formatRelative } from '../api';
import type { DiscoveredModel, ModelItem, ProviderItem, ProviderState, SettingsPayload, StatusFn } from '../types';
import { Modal } from './Modal';

const TYPE_LABELS: Record<string, string> = { language: 'LLM', vision: 'VLM', embedding: 'Embedding' };
const typeLabel = (t: string) => TYPE_LABELS[t] || t || 'LLM';

const TABS = [
  { id: 'models', label: 'Models & Providers' },
  { id: 'storage', label: 'Storage & Cleanup' },
];

const statusMeta = (p: ProviderItem) =>
  !p.requires_api_key ? { dot: 'ready', tip: 'No API key required (local)' }
    : p.has_api_key ? { dot: 'ready', tip: p.stored_api_key ? 'API key saved' : 'API key configured via .env' }
      : { dot: 'missing', tip: 'API key missing' };

interface Props {
  open: boolean; onClose: () => void; status: StatusFn;
  onModelsChanged: () => void; onSourcesChanged: () => void; onSyncNow: () => void;
}

export function SettingsModal({ open, onClose, status, onModelsChanged, onSourcesChanged, onSyncNow }: Props) {
  const [tab, setTab] = useState('models');
  const [provState, setProvState] = useState<ProviderState | null>(null);
  const [storage, setStorage] = useState<SettingsPayload | null>(null);
  const [loadingProv, setLoadingProv] = useState(false);
  const [loadingStorage, setLoadingStorage] = useState(false);

  const [formOpen, setFormOpen] = useState(false);
  const [editId, setEditId] = useState('');
  const [kind, setKind] = useState('ollama');
  const [name, setName] = useState('');
  const [baseUrl, setBaseUrl] = useState('');
  const [apiKey, setApiKey] = useState('');
  const [testMsg, setTestMsg] = useState<{ text: string; ok: boolean } | null>(null);
  const [busy, setBusy] = useState<string | null>(null);

  const [discoverPid, setDiscoverPid] = useState('');
  const [discoverTitle, setDiscoverTitle] = useState('');
  const [discovered, setDiscovered] = useState<DiscoveredModel[]>([]);
  const [discoverFilter, setDiscoverFilter] = useState('');
  const [discoverType, setDiscoverType] = useState('all');

  const [roles, setRoles] = useState({ genPrimary: '', genFallback: '', utility: '', vision: '', embedding: '' });
  const [needsSync, setNeedsSync] = useState(false);

  const applyProv = useCallback((s: ProviderState) => {
    setProvState(s);
    const d = s.defaults || {};
    setRoles({
      genPrimary: d.generation?.[0] || '', genFallback: d.generation?.[1] || '',
      utility: d.utility?.[0] || '', vision: d.vision?.[0] || '', embedding: d.embedding || '',
    });
  }, []);

  const loadProviders = useCallback(async () => {
    setLoadingProv(true);
    try { applyProv(await api<ProviderState>('/api/providers')); }
    catch (e) { status(errMsg(e, 'Failed to load providers'), true); }
    finally { setLoadingProv(false); }
  }, [applyProv, status]);

  const loadStorage = useCallback(async () => {
    setLoadingStorage(true);
    try { setStorage(await api<SettingsPayload>('/api/settings')); }
    catch (e) { status(errMsg(e, 'Failed to load settings'), true); }
    finally { setLoadingStorage(false); }
  }, [status]);

  useEffect(() => { if (open) { void loadProviders(); void loadStorage(); } }, [open, loadProviders, loadStorage]);

  const presets = provState?.presets || [];
  const providers = provState?.providers || [];
  const models = provState?.models || [];
  const langModels = useMemo(() => models.filter((m) => m.type === 'language' || m.type === 'vision'), [models]);
  const visionModels = useMemo(() => models.filter((m) => m.type === 'vision'), [models]);
  const embModels = useMemo(() => models.filter((m) => m.type === 'embedding'), [models]);

  const runBusy = async (key: string, fn: () => Promise<void>, fallbackErr: string) => {
    setBusy(key);
    try { await fn(); } catch (e) { status(errMsg(e, fallbackErr), true); } finally { setBusy(null); }
  };

  const openForm = (p?: ProviderItem) => {
    const def = presets.find((x) => x.kind === 'ollama') || presets[0];
    setEditId(p?.id || '');
    setKind(p?.kind || def?.kind || 'ollama');
    setName(p?.name || def?.name || 'Ollama (Local)');
    setBaseUrl(p?.base_url || def?.base_url || 'http://localhost:11434/v1');
    setApiKey('');
    setTestMsg(null);
    setFormOpen(true);
  };

  const handleTest = async () => {
    setBusy('test');
    setTestMsg({ text: 'Testing…', ok: true });
    try {
      const res = await api<{ ok: boolean; models_count?: number; error?: string }>('/api/providers/test', {
        method: 'POST',
        body: { provider_id: editId || null, kind, base_url: baseUrl.trim(), api_key: apiKey.trim() },
      });
      setTestMsg(res.ok ? { text: `Connected · ${res.models_count ?? 0} models`, ok: true } : { text: res.error || 'Connection failed', ok: false });
    } catch (e) { setTestMsg({ text: errMsg(e, 'Connection failed'), ok: false }); }
    finally { setBusy(null); }
  };

  const handleSaveProvider = () => {
    if (!baseUrl.trim()) { status('Base URL is required', true); return; }
    void runBusy('saveProv', async () => {
      applyProv(await api<ProviderState>('/api/providers', {
        method: 'POST',
        body: { id: editId || null, kind, name: name.trim(), base_url: baseUrl.trim(), api_key: apiKey.trim() || null },
      }));
      setFormOpen(false);
      status('Provider saved');
    }, 'Save failed');
  };

  const handleDiscover = (p: ProviderItem) =>
    runBusy(`disc:${p.id}`, async () => {
      const res = await api<{ models: DiscoveredModel[] }>(`/api/providers/${encodeURIComponent(p.id)}/discover`, { method: 'POST', body: {} });
      setDiscoverPid(p.id);
      setDiscoverTitle(`Discover models — ${p.name}`);
      setDiscoverFilter('');
      setDiscoverType('all');
      setDiscovered((res.models || []).map((m) => ({ ...m, _selected: Boolean(m.registered) })));
    }, 'Discovery failed');

  const handleDeleteProvider = (p: ProviderItem) => {
    if (!window.confirm(`Delete provider "${p.name}" and its registered models?`)) return;
    void runBusy(`del:${p.id}`, async () => {
      applyProv(await api<ProviderState>(`/api/providers/${encodeURIComponent(p.id)}`, { method: 'DELETE' }));
      if (discoverPid === p.id) setDiscoverPid('');
      onModelsChanged();
      status('Provider deleted');
    }, 'Delete failed');
  };

  const handleApplyDiscovered = () => {
    const toAdd = discovered.filter((m) => m._selected && !m.registered);
    const toRemove = discovered.filter((m) => !m._selected && m.registered && m.ref);
    if (!toAdd.length && !toRemove.length) { status('No changes to apply'); return; }
    void runBusy('discover', async () => {
      let latest: ProviderState | null = null;
      if (toAdd.length) {
        latest = await api<ProviderState>('/api/providers/models', {
          method: 'POST',
          body: { models: toAdd.map((m) => ({ provider_id: discoverPid, model: m.id, type: m.type, context_window: m.context_window ?? null })) },
        });
      }
      for (const m of toRemove) {
        latest = await api<ProviderState>(`/api/providers/models?ref=${encodeURIComponent(m.ref!)}`, { method: 'DELETE' });
      }
      if (latest) applyProv(latest);
      setDiscoverPid('');
      onModelsChanged();
      status('Models updated');
    }, 'Failed to update models');
  };

  const handleSaveDefaults = () =>
    runBusy('defaults', async () => {
      const next = await api<ProviderState>('/api/providers/defaults', {
        method: 'POST',
        body: {
          generation: Array.from(new Set([roles.genPrimary, roles.genFallback].filter(Boolean))),
          utility: roles.utility ? [roles.utility] : [],
          vision: roles.vision ? [roles.vision] : [],
          embedding: roles.embedding || '',
        },
      });
      applyProv(next);
      setNeedsSync(Boolean(next.needs_sync));
      onModelsChanged();
      status('Role assignments saved');
    }, 'Failed to save defaults');

  const filteredDiscovered = useMemo(() => {
    const q = discoverFilter.trim().toLowerCase();
    return discovered.filter((m) => (discoverType === 'all' || m.type === discoverType) && (!q || m.id.toLowerCase().includes(q)));
  }, [discovered, discoverFilter, discoverType]);

  const roleDefs: { key: keyof typeof roles; label: string; note: string; items: ModelItem[]; allowEmpty?: boolean }[] = [
    { key: 'genPrimary', label: 'Answer model (primary)', note: 'Main model used to answer questions and call tools.', items: langModels },
    { key: 'genFallback', label: 'Answer model (fallback)', note: 'Backup model used automatically if the primary fails or is rate-limited.', items: langModels, allowEmpty: true },
    { key: 'utility', label: 'Utility', note: 'Fast, lightweight model for routing, condensing follow-ups, and classification.', items: langModels },
    { key: 'vision', label: 'Vision', note: 'Multimodal model used to read charts, figures, and images in documents.', items: visionModels.length ? visionModels : langModels },
    { key: 'embedding', label: 'Embeddings', note: 'Encodes document chunks for vector search. Switching keeps old indexes intact.', items: embModels.length ? embModels : models },
  ];

  const renderOptions = (items: ModelItem[], selected: string, allowEmpty?: boolean) => {
    const seen = new Set<string>();
    const out = allowEmpty ? [{ v: '', l: 'None' }] : [];
    for (const m of items) if (m.ref && !seen.has(m.ref)) { seen.add(m.ref); out.push({ v: m.ref, l: formatModelLabel(m.ref) }); }
    if (selected && !seen.has(selected)) out.push({ v: selected, l: formatModelLabel(selected) });
    return out.map((o) => <option key={o.v || '__empty__'} value={o.v}>{o.l}</option>);
  };

  const autoCleanDays = storage?.auto_clean_days || 0;
  const dayOptions = useMemo(() => {
    const base = [0, 7, 30, 60, 90, 180];
    if (autoCleanDays > 0 && !base.includes(autoCleanDays)) base.push(storage?.ttl_days || autoCleanDays);
    return base;
  }, [autoCleanDays, storage?.ttl_days]);

  const handlePrune = (scope: string) => {
    if (!window.confirm(`Remove the search index for this folder?\n\n${scope}\n\nThe files on disk are not touched.`)) return;
    void runBusy(`clean:${scope}`, async () => {
      await api('/api/prune?scope=' + encodeURIComponent(scope), { method: 'POST' });
      await loadStorage();
      onSourcesChanged();
      status('Index cleaned');
    }, 'Cleanup failed');
  };

  const handleCleanAll = () => {
    if (!window.confirm('Remove the search index for ALL indexed folders?\n\nThe files on disk are not touched.')) return;
    void runBusy('cleanAll', async () => {
      const s = await api<SettingsPayload>('/api/settings');
      await Promise.all((s.folders || []).map((f) => api('/api/prune?scope=' + encodeURIComponent(f.scope), { method: 'POST' })));
      await loadStorage();
      onSourcesChanged();
      status('All indexes cleaned');
    }, 'Cleanup failed');
  };

  return (
    <Modal open={open} onClose={onClose} title="Settings" size="wide" tabs={TABS} activeTab={tab} onTabChange={setTab}>
      {tab === 'models' ? (
        <div>
          <section className="settings-group">
            <div className="section-head-row">
              <div>
                <h4>AI Providers</h4>
                <p className="muted settings-note">Connect cloud APIs (OpenRouter, OpenAI, Gemini, DeepSeek, Groq) or local servers (Ollama, LM Studio, vLLM).</p>
              </div>
              <button type="button" className="small" onClick={() => openForm()}>+ Add provider</button>
            </div>
            <div className="provider-list">
              {loadingProv && !providers.length ? <div className="muted">Loading…</div>
                : providers.length ? providers.map((p) => {
                  const meta = statusMeta(p);
                  return (
                    <div key={p.id} className="provider-row">
                      <div className="provider-info">
                        <div className="provider-title-row">
                          <span className="provider-name">{p.name}</span>
                          <span className={`status-dot ${meta.dot}`} title={meta.tip} aria-label={meta.tip} />
                        </div>
                        <div className="provider-url" title={p.base_url}>{p.base_url}</div>
                      </div>
                      <div className="provider-actions">
                        <button type="button" className="ghost small" onClick={() => void handleDiscover(p)}>Discover</button>
                        <button type="button" className="ghost small" onClick={() => openForm(p)}>Edit</button>
                        {providers.length > 1 && <button type="button" className="ghost danger small" onClick={() => handleDeleteProvider(p)}>Delete</button>}
                      </div>
                    </div>
                  );
                }) : <div className="muted">No providers configured.</div>}
            </div>

            {formOpen && (
              <div className="provider-form-card">
                <div className="section-head-row">
                  <h5>{editId ? 'Edit provider' : 'Add provider'}</h5>
                  <button type="button" className="ghost small" onClick={() => setFormOpen(false)}>Cancel</button>
                </div>
                <div className="form-grid">
                  <label className="form-field"><span>Preset</span>
                    <select disabled={Boolean(editId)} value={kind} onChange={(e) => {
                      const k = e.target.value;
                      setKind(k);
                      if (!editId) { const pr = presets.find((x) => x.kind === k); if (pr) { setName(pr.name); setBaseUrl(pr.base_url); } }
                    }}>
                      {presets.map((pr) => <option key={pr.kind} value={pr.kind}>{pr.name}</option>)}
                    </select>
                  </label>
                  <label className="form-field"><span>Display name</span>
                    <input type="text" value={name} placeholder="e.g. Ollama (Local)" onChange={(e) => setName(e.target.value)} />
                  </label>
                  <label className="form-field form-field-full"><span>Base URL</span>
                    <input type="url" value={baseUrl} placeholder="https://api.openai.com/v1" onChange={(e) => setBaseUrl(e.target.value)} />
                  </label>
                  <label className="form-field form-field-full"><span>API Key</span>
                    <input type="password" autoComplete="off" value={apiKey} placeholder="Optional for local providers; leave blank to keep existing or use .env" onChange={(e) => setApiKey(e.target.value)} />
                  </label>
                </div>
                <div className="form-actions-row">
                  <button type="button" className={`ghost small${busy === 'test' ? ' loading' : ''}`} disabled={busy === 'test'} onClick={() => void handleTest()}>Test connection</button>
                  <span className={`test-msg${testMsg ? (testMsg.ok ? ' ok' : ' err') : ''}`}>{testMsg?.text || ''}</span>
                  <button type="button" className={`small${busy === 'saveProv' ? ' loading' : ''}`} disabled={busy === 'saveProv'} onClick={handleSaveProvider}>Save provider</button>
                </div>
              </div>
            )}

            {discoverPid && (
              <div className="provider-form-card">
                <div className="section-head-row">
                  <h5>{discoverTitle}</h5>
                  <button type="button" className="ghost small" onClick={() => setDiscoverPid('')}>Close</button>
                </div>
                <div className="discover-controls">
                  <input type="search" value={discoverFilter} placeholder="Filter models by id…" onChange={(e) => setDiscoverFilter(e.target.value)} />
                  <button type="button" className={`small${busy === 'discover' ? ' loading' : ''}`} disabled={busy === 'discover'} onClick={handleApplyDiscovered}>Apply selection</button>
                </div>
                <div className="discover-filters" role="group" aria-label="Filter by model type">
                  {['all', 'language', 'vision', 'embedding'].map((t) => (
                    <button key={t} type="button" className={`filter-pill${discoverType === t ? ' active' : ''}`} aria-pressed={discoverType === t} onClick={() => setDiscoverType(t)}>
                      {t === 'all' ? 'All' : typeLabel(t)}
                    </button>
                  ))}
                </div>
                <div className="discover-list">
                  {filteredDiscovered.length ? filteredDiscovered.map((m) => (
                    <div key={m.id} className="discover-item">
                      <input type="checkbox" checked={Boolean(m._selected)} onChange={(e) => setDiscovered((p) => p.map((x) => (x.id === m.id ? { ...x, _selected: e.target.checked } : x)))} />
                      <span className="discover-item-id" title={m.id}>{m.id}</span>
                      {m.registered && <span className="badge ok">Added</span>}
                      <span className="badge discover-type-badge">{typeLabel(m.type)}</span>
                    </div>
                  )) : <div className="muted">No matching models.</div>}
                </div>
              </div>
            )}
          </section>

          <details className="settings-group settings-collapse">
            <summary className="settings-collapse-head">Registered models <span className="muted">({models.length})</span></summary>
            <div className="settings-collapse-body model-chip-list">
              {models.length ? models.map((m) => (
                <span key={m.ref} className="model-chip" title={m.ref}>
                  <span>{formatModelLabel(m.ref)}</span>
                  <span className="model-chip-type">{typeLabel(m.type)}</span>
                  <button type="button" className="model-chip-del" aria-label="Remove model" onClick={() =>
                    void runBusy(`delm:${m.ref}`, async () => {
                      applyProv(await api<ProviderState>(`/api/providers/models?ref=${encodeURIComponent(m.ref)}`, { method: 'DELETE' }));
                      onModelsChanged();
                      status('Model removed');
                    }, 'Remove failed')
                  }>×</button>
                </span>
              )) : <span className="muted">No registered models yet.</span>}
            </div>
          </details>

          <section className="settings-group">
            <div className="settings-subhead">Role assignments</div>
            <div className="role-grid">
              {roleDefs.map((r) => (
                <label key={r.key} className="settings-field">
                  <span className="role-label"><span>{r.label}</span><small className="role-note">{r.note}</small></span>
                  <select value={roles[r.key]} onChange={(e) => setRoles((p) => ({ ...p, [r.key]: e.target.value }))}>
                    {renderOptions(r.items, roles[r.key], r.allowEmpty)}
                  </select>
                </label>
              ))}
            </div>
            {provState?.active_collection && (
              <p className="muted settings-note">
                Active collection: <code>{provState.active_collection}</code> (dim: {provState.embedding_dim || 'auto-detect on sync'})
              </p>
            )}
            <div className="form-actions-row">
              <button type="button" className={`small${busy === 'defaults' ? ' loading' : ''}`} disabled={busy === 'defaults'} onClick={() => void handleSaveDefaults()}>Save role assignments</button>
            </div>
            {needsSync && (
              <div className="sync-banner">
                <span>Switched embedding model — this collection has no vectors for the current folder yet.</span>
                <button type="button" className="small" onClick={() => { setNeedsSync(false); onClose(); onSyncNow(); }}>Sync folder now</button>
              </div>
            )}
          </section>
        </div>
      ) : (
        <section className="settings-group">
          <label className="settings-field" htmlFor="autoCleanDays">
            <span>Auto-clear search index for folders unused for</span>
            <select id="autoCleanDays" value={String(autoCleanDays)} onChange={(e) =>
              void api('/api/settings', { method: 'POST', body: { auto_clean_days: Number(e.target.value) } })
                .then(loadStorage).catch((err) => status(errMsg(err), true))
            }>
              {dayOptions.map((d) => <option key={d} value={String(d)}>{d === 0 ? 'Never' : `${d} days`}</option>)}
            </select>
          </label>
          <p className="muted settings-note">
            {autoCleanDays > 0
              ? `Cached search indexes (vectors, text chunks, and figures) for folders not opened in ${autoCleanDays} days are removed from the app's local database on startup.`
              : "Cached search indexes stay in the app's local database until you remove them here."}
          </p>
          <div className="settings-subhead">Indexed folders</div>
          <div className="folder-list">
            {loadingStorage && !storage ? <div className="muted">Loading…</div>
              : storage?.folders?.length ? storage.folders.map((f) => (
                <div key={f.scope} className="folder-row">
                  <div className="folder-name">{f.scope}</div>
                  <div className="folder-meta">{f.files} files · {formatRelative(f.last_used)}</div>
                  <button type="button" className={`ghost danger small${busy === `clean:${f.scope}` ? ' loading' : ''}`} disabled={busy === `clean:${f.scope}`} onClick={() => handlePrune(f.scope)}>Clear index</button>
                </div>
              )) : <div className="muted">No indexed folders.</div>}
          </div>
          <div className="settings-actions">
            <button type="button" className={`ghost danger${busy === 'cleanAll' ? ' loading' : ''}`} disabled={busy === 'cleanAll'} onClick={handleCleanAll}>Clear all search indexes</button>
          </div>
          <p className="muted settings-note">Files on disk are never deleted — only the search index.</p>
        </section>
      )}
    </Modal>
  );
}
