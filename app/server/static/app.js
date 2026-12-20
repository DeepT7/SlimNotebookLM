import { escapeHtml, renderMarkdown, sourcesHtml } from './markdown.js?v=52';
import { initDocumentsUI, openDocumentModal } from './documents_ui.js?v=51';
import { initSlidesUI, openSlidesModal } from './slides_ui.js?v=51';
import { formatModelLabel, initProvidersUI, loadProviders } from './providers_ui.js?v=39';
import { closeViewer, getActiveViewerPath, initViewerUI, openDocument } from './viewer_ui.js?v=54';

const $ = (id) => document.getElementById(id);
const baseName = (p) => String(p || '').split('/').filter(Boolean).pop() || p;
const pref = (k, v) => {
  try {
    if (v === undefined) return localStorage.getItem(k);
    v === null || v === '' ? localStorage.removeItem(k) : localStorage.setItem(k, v);
  } catch {
    return null;
  }
};

const KEYS = {
  conv: 'docintel_conversation_id',
  ext: 'docintel_external_search',
  think: 'docintel_thinking',
  model: 'docintel_model',
  srcOpen: 'docintel_sources_open',
  histOpen: 'docintel_history_open',
  sidebarWidth: 'docintel_sidebar_width_px',
  sidebarCollapsed: 'docintel_sidebar_collapsed',
};

let conversationId = pref(KEYS.conv) || '';
let allowExternal = pref(KEYS.ext) === '1';
let thinkingMode = pref(KEYS.think) === '1';
let selectedModel = pref(KEYS.model) || '';
let workingSet = [];
let allSources = [];
let excludedSet = new Set();
let activeController = null;
let isSending = false;
let activeMenu = null;
let saveTimer = null;
let statusTimer;
const pollingJobs = new Set();

function status(msg, isErr = false) {
  const el = $('status');
  if (!el) return;
  el.textContent = msg;
  el.classList.toggle('err', isErr);
  el.classList.add('show');
  clearTimeout(statusTimer);
  statusTimer = setTimeout(() => el.classList.remove('show'), 2400);
}

async function run(btn, okMsg, fn) {
  if (btn) { btn.classList.add('loading'); btn.disabled = true; }
  try {
    await fn();
    if (okMsg) status(okMsg);
    return true;
  } catch (e) {
    status(e?.message || 'Request failed', true);
    return false;
  } finally {
    if (btn) { btn.classList.remove('loading'); btn.disabled = false; }
  }
}

async function readBody(res) {
  const raw = await res.text();
  try { return raw ? JSON.parse(raw) : null; } catch { return raw; }
}

async function api(url, { method = 'GET', body, signal } = {}) {
  const opt = { method, headers: {}, signal };
  if (body !== undefined) {
    opt.headers['Content-Type'] = 'application/json';
    opt.body = JSON.stringify(body);
  }
  const res = await fetch(url, opt);
  const data = await readBody(res);
  if (!res.ok) throw new Error(data?.detail || res.statusText || `HTTP ${res.status}`);
  return data;
}

async function downloadFile(url, body, fallbackName) {
  const res = await fetch(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!res.ok) {
    const data = await readBody(res);
    throw new Error(data?.detail || res.statusText || `HTTP ${res.status}`);
  }
  const blob = await res.blob();
  const disp = res.headers.get('Content-Disposition') || '';
  const match = disp.match(/filename="?([^";]+)"?/i);
  const blobUrl = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = blobUrl;
  a.download = match ? match[1] : fallbackName;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(blobUrl), 1000);
}

const storeConv = (id) => { conversationId = id; pref(KEYS.conv, id); };
const convQuery = () => '?conversation_id=' + encodeURIComponent(conversationId);

async function ensureConversation() {
  if (conversationId) return conversationId;
  const r = await api('/api/conversation/new', { method: 'POST', body: {} });
  storeConv(r.conversation_id);
  return conversationId;
}

async function streamAsk(body, onEvent, signal) {
  const res = await fetch('/api/ask/stream', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', Accept: 'text/event-stream' },
    body: JSON.stringify(body),
    signal,
  });
  if (!res.ok) {
    const data = await readBody(res);
    throw new Error(data?.detail || res.statusText || `HTTP ${res.status}`);
  }
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buf = '';
  const flush = (block) => {
    let event = 'message';
    const data = [];
    for (const line of block.split('\n')) {
      if (!line || line.startsWith(':')) continue;
      if (line.startsWith('event:')) event = line.slice(6).trim();
      else if (line.startsWith('data:')) data.push(line.slice(5).replace(/^ /, ''));
    }
    if (!data.length) return;
    let payload = {};
    try { payload = JSON.parse(data.join('\n')); } catch {}
    onEvent(event, payload);
  };
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buf += decoder.decode(value, { stream: true });
    for (let idx; (idx = buf.indexOf('\n\n')) >= 0; buf = buf.slice(idx + 2)) flush(buf.slice(0, idx));
  }
  buf += decoder.decode();
  if (buf.trim()) flush(buf);
}

/* ------------------------------------------------------------------- chat */
function scrollDown(force = false) {
  const m = $('messages');
  if (m && (force || m.scrollHeight - m.scrollTop - m.clientHeight < 80)) m.scrollTop = m.scrollHeight;
}

function showEmpty() {
  $('msglist').innerHTML =
    '<div class="empty"><img src="/static/assets/logo.svg" alt="" class="empty-logo">' +
    '<h2>Ask your documents</h2>' +
    '<p>Pick a folder on the left, update the index, then ask anything.</p></div>';
}

function renderWorkingSet(docs) {
  workingSet = Array.isArray(docs) ? docs : [];
  $('workingset').innerHTML = workingSet.map((p) =>
    `<span class="chip" title="${escapeHtml(p)}"><button type="button" class="chip-label chip-open" data-path="${escapeHtml(p)}" title="View ${escapeHtml(p)}">${escapeHtml(baseName(p))}</button>` +
    `<button class="chip-x" data-path="${escapeHtml(p)}" aria-label="Unpin">×</button></span>`,
  ).join('');
}

function msgHtml(role, text, thinking = false, sources = [], externalSources = []) {
  if (role === 'user') return `<div class="msg user"><div class="bubble">${escapeHtml(text)}</div></div>`;
  const body = thinking ? escapeHtml(text) : renderMarkdown(text) + sourcesHtml(sources, externalSources);
  return `<div class="msg bot"><img src="/static/assets/avatar.svg" alt="AI" class="avatar"><div class="content md${thinking ? ' thinking' : ''}">${body}</div></div>`;
}

function appendMsg(role, text, thinking = false, sources = [], externalSources = []) {
  const list = $('msglist');
  list.querySelector('.empty')?.remove();
  list.insertAdjacentHTML('beforeend', msgHtml(role, text, thinking, sources, externalSources));
  scrollDown(role === 'user' || thinking);
  return list.lastElementChild;
}

function autoGrow(el) {
  el.style.height = 'auto';
  el.style.height = Math.min(el.scrollHeight, 200) + 'px';
}

function abortActiveAsk() {
  activeController?.abort();
  activeController = null;
  isSending = false;
}

async function startNewChat() {
  abortActiveAsk();
  const r = await api('/api/conversation/new', { method: 'POST', body: {} });
  storeConv(r.conversation_id);
  renderWorkingSet([]);
  showEmpty();
  await Promise.all([loadState(), loadHistory()]);
}

async function send() {
  if (isSending) return;
  const input = $('aq');
  const query = input.value.trim();
  if (!query) return;

  const btn = $('btnAsk');
  const controller = new AbortController();
  isSending = true;
  activeController = controller;

  appendMsg('user', query);
  input.value = '';
  autoGrow(input);
  const thinking = appendMsg('assistant', 'Processing…', true);
  const statusEl = thinking.querySelector('.content');
  if (btn) { btn.classList.add('loading'); btn.disabled = true; }

  try {
    await ensureConversation();
    if (controller.signal.aborted) return;

    let result = null;
    let streamError = null;
    await streamAsk(
      {
        query,
        use_selection: true,
        conversation_id: conversationId,
        allow_external: allowExternal,
        thinking: thinkingMode,
        model: selectedModel || null,
      },
      (event, data) => {
        if (event === 'status' && data.message) {
          statusEl.textContent = data.message;
          scrollDown(false);
        } else if (event === 'done') result = data;
        else if (event === 'error') streamError = data.message || 'request failed';
      },
      controller.signal,
    );

    thinking.remove();
    if (controller.signal.aborted) return;
    if (result) {
      appendMsg('assistant', result.answer || '(no answer)', false, result.sources || [], result.external_sources || []);
      if (result.working_set) renderWorkingSet(result.working_set);
      loadHistory().catch(() => null);
      status('Answer ready');
    } else {
      appendMsg('assistant', 'Error: ' + (streamError || 'stream ended before the answer'));
      status(streamError || 'request failed', true);
    }
  } catch (e) {
    thinking.remove();
    if (e?.name === 'AbortError') return;
    appendMsg('assistant', 'Error: ' + (e?.message || 'request failed'));
    status(e?.message || 'request failed', true);
  } finally {
    if (activeController === controller) { activeController = null; isSending = false; }
    if (btn) { btn.classList.remove('loading'); btn.disabled = false; }
    input.focus();
  }
}

async function loadSession() {
  try {
    const s = await api('/api/session' + convQuery());
    if (Array.isArray(s) && s.length) {
      $('msglist').innerHTML = s.map((m) => msgHtml(m.role, m.content)).join('');
      scrollDown(true);
    } else showEmpty();
  } catch {
    showEmpty();
  }
}

/* ----------------------------------------------------------- chat history */
const PIN_SVG = '<svg class="chat-pin-icon" viewBox="0 0 24 24" aria-hidden="true"><path d="M15 4v5l3 3v2h-5v6l-1 2-1-2v-6H6v-2l3-3V4h6z"/></svg>';

function formatChatTime(ts) {
  if (!ts) return '';
  const diff = Math.max(0, Math.floor(Date.now() / 1000 - ts));
  if (diff < 60) return 'just now';
  if (diff < 3600) return `${Math.floor(diff / 60)}m ago`;
  if (diff < 86400) return `${Math.floor(diff / 3600)}h ago`;
  return `${Math.floor(diff / 86400)}d ago`;
}

function closeChatMenu() {
  const menu = $('chatMenu');
  if (menu) menu.hidden = true;
  document.querySelectorAll('.chat-item.menu-open').forEach((el) => el.classList.remove('menu-open'));
  activeMenu = null;
}

function openChatMenu(btn, item) {
  const menu = $('chatMenu');
  if (!menu || !item) return;
  const convId = item.dataset.convId || '';
  if (activeMenu?.convId === convId && !menu.hidden) { closeChatMenu(); return; }

  closeChatMenu();
  const pinned = item.dataset.pinned === '1';
  activeMenu = { convId, pinned, title: item.dataset.title || '' };
  item.classList.add('menu-open');
  const pinLabel = menu.querySelector('[data-pin-label]');
  if (pinLabel) pinLabel.textContent = pinned ? 'Unpin' : 'Pin';

  menu.hidden = false;
  const b = btn.getBoundingClientRect();
  const m = menu.getBoundingClientRect();
  menu.style.left = `${Math.max(8, Math.min(b.right + 6, window.innerWidth - m.width - 8))}px`;
  menu.style.top = `${Math.max(8, Math.min(b.bottom + 4, window.innerHeight - m.height - 8))}px`;
}

async function loadHistory() {
  const box = $('historyList');
  if (!box) return;
  closeChatMenu();
  try {
    const all = await api('/api/conversations');
    const visible = (all || []).filter((c) => (c.messages || 0) > 0 || c.conversation_id === conversationId);
    if (!visible.length) { box.innerHTML = '<div class="muted">No past chats yet.</div>'; return; }

    box.innerHTML = visible.map((c) => {
      const title = c.title || 'New chat';
      const count = c.messages || 0;
      const when = formatChatTime(c.updated_at);
      return (
        `<div class="chat-item${c.conversation_id === conversationId ? ' active' : ''}" ` +
        `data-conv-id="${escapeHtml(c.conversation_id)}" data-pinned="${c.pinned ? '1' : '0'}" data-title="${escapeHtml(title)}">` +
        `<div class="chat-main"><div class="chat-title-row">${c.pinned ? PIN_SVG : ''}` +
        `<div class="chat-title" title="${escapeHtml(title)}">${escapeHtml(title)}</div></div>` +
        `<div class="chat-meta">${count} msg${count === 1 ? '' : 's'}${when ? ' · ' + when : ''}</div></div>` +
        `<button class="chat-menu-btn" type="button" title="Chat options" aria-label="Chat options" aria-haspopup="menu">⋮</button></div>`
      );
    }).join('');
  } catch {
    box.innerHTML = '<div class="muted">Could not load chats.</div>';
  }
}

async function handleChatMenuAction(action) {
  if (!activeMenu) return;
  const { convId, pinned, title } = activeMenu;
  closeChatMenu();
  try {
    if (action === 'pin') {
      await api('/api/conversation/' + encodeURIComponent(convId), { method: 'PATCH', body: { pinned: !pinned } });
      await loadHistory();
      status(!pinned ? 'Chat pinned' : 'Chat unpinned');
    } else if (action === 'rename') {
      const next = window.prompt('Rename chat (leave blank to restore auto title):', title || '');
      if (next === null) return;
      await api('/api/conversation/' + encodeURIComponent(convId), { method: 'PATCH', body: { title: next.trim() } });
      await loadHistory();
      status('Chat renamed');
    } else if (action === 'remove') {
      await api('/api/conversation/' + encodeURIComponent(convId), { method: 'DELETE' });
      if (convId === conversationId) await startNewChat();
      else await loadHistory();
      status('Chat removed');
    }
  } catch (e) {
    status(e?.message || 'Action failed', true);
  }
}

/* -------------------------------------------------------- folder & sources */
function updateSourceHint() {
  const total = allSources.length;
  const active = total - excludedSet.size;
  $('srcHint').textContent = !total ? '' : active === 0 ? `0/${total} selected · No-Context mode` : `${active}/${total} selected`;
}

function syncViewingHighlight(path = getActiveViewerPath()) {
  document.querySelectorAll('#sources .src-item').forEach((row) => {
    row.classList.toggle('viewing', Boolean(path) && row.dataset.path === path);
  });
}

function renderSources() {
  const el = $('sources');
  const active = getActiveViewerPath();
  el.innerHTML = allSources.length
    ? allSources.map((p) =>
        `<div class="src-item${active && active === p ? ' viewing' : ''}" data-path="${escapeHtml(p)}">` +
        `<input type="checkbox" data-path="${escapeHtml(p)}" aria-label="Include ${escapeHtml(baseName(p))}"${excludedSet.has(p) ? '' : ' checked'}>` +
        `<button type="button" class="src-open" data-path="${escapeHtml(p)}" title="View ${escapeHtml(p)}">${escapeHtml(baseName(p))}</button></div>`,
      ).join('')
    : '<div class="muted">No indexed files. Pick a folder and resync.</div>';
  updateSourceHint();
}

async function loadSources() {
  const [srcRes, failRes] = await Promise.allSettled([api('/api/sources'), api('/api/index/failures')]);
  allSources = srcRes.status === 'fulfilled' ? (srcRes.value || []).map((s) => s.path).filter(Boolean) : [];
  const valid = new Set(allSources);
  excludedSet = new Set([...excludedSet].filter((p) => valid.has(p)));
  renderSources();

  const failures = failRes.status === 'fulfilled' ? failRes.value || [] : [];
  $('failures').innerHTML = failures.length
    ? `<div class="failures-head">${failures.length} ${failures.length === 1 ? 'file' : 'files'} could not be indexed</div>` +
      failures.map((f) =>
        `<div class="fail-item"><span class="fail-name" title="${escapeHtml(f.rel_path)}">${escapeHtml(baseName(f.rel_path))}</span>` +
        `<span class="fail-msg">${escapeHtml(f.error || 'unknown error')}</span></div>`,
      ).join('')
    : '';
}

async function saveSelectionNow() {
  clearTimeout(saveTimer);
  saveTimer = null;
  try { await api('/api/selection', { method: 'POST', body: { paths: [...excludedSet] } }); }
  catch (e) { status(e.message, true); }
}

async function loadState() {
  const s = await api('/api/state' + convQuery());
  $('state').textContent = 'scope: ' + (s.scope || '(none)');
  renderWorkingSet(s.active_docs || []);
  excludedSet = new Set(s.excluded_docs || []);
}

async function useFolder(path, btn) {
  path = (path || '').trim();
  if (!path) { status('Select a folder', true); return false; }
  return run(btn, 'Folder selected', async () => {
    abortActiveAsk();
    closeViewer();
    try { await api('/api/scope', { method: 'POST', body: { path, conversation_id: conversationId } }); }
    catch (e) { $('state').textContent = e.message || 'Folder not found'; throw e; }
    renderWorkingSet([]);
    showEmpty();
    await loadState();
    await Promise.all([loadSources(), loadSession(), loadHistory()]);
  });
}

async function pollIndexJob(jobId) {
  if (pollingJobs.has(jobId)) return;
  pollingJobs.add(jobId);
  $('state').textContent = 'Indexing…';
  let lastDone = 0, refreshing = false, failures = 0;
  try {
    let job = null;
    for (;;) {
      await new Promise((r) => setTimeout(r, 1000));
      try {
        job = await api('/api/job/' + encodeURIComponent(jobId));
        failures = 0;
      } catch {
        if (++failures >= 3) { job = null; break; }
        continue;
      }
      const p = job?.progress;
      if (p?.total) {
        $('state').textContent = `Indexing ${p.done}/${p.total}${p.current ? ` (${p.current})` : ''}…`;
        if (p.done > lastDone && !refreshing) {
          lastDone = p.done;
          refreshing = true;
          loadSources().catch(() => null).finally(() => { refreshing = false; });
        }
      }
      if (!job || job.status === 'done' || job.status === 'error') break;
    }
    if (!job || job.status === 'error') {
      status(job?.error || 'Index failed', true);
      $('state').textContent = '';
      return;
    }
    await loadSources();
    const failed = job.result?.failed ? Object.keys(job.result.failed).length : 0;
    $('state').textContent = failed ? `Index updated · ${failed} ${failed === 1 ? 'file' : 'files'} skipped (see Sources)` : 'Index updated';
    if (failed) status(`${failed} ${failed === 1 ? 'file' : 'files'} could not be indexed`, true);
  } finally {
    pollingJobs.delete(jobId);
  }
}

async function syncIndex(btn) {
  return run(btn, 'Indexing started', async () => {
    const r = await api('/api/sync', { method: 'POST', body: {} });
    if (r?.job_id) pollIndexJob(r.job_id);
    else await loadSources();
  });
}

/* --------------------------------------------------------------- settings */
function formatRelative(ts) {
  if (!ts) return 'never used';
  const days = Math.floor((Date.now() / 1000 - ts) / 86400);
  if (days <= 0) return 'used today';
  if (days === 1) return 'used yesterday';
  return days < 30 ? `used ${days} days ago` : `used ${Math.floor(days / 30)} months ago`;
}

async function loadSettings() {
  const s = await api('/api/settings');
  const days = s.auto_clean_days || 0;
  const select = $('autoCleanDays');
  if (![...select.options].some((o) => Number(o.value) === days)) {
    const opt = document.createElement('option');
    opt.value = String(s.ttl_days || days);
    opt.textContent = `${s.ttl_days || days} days`;
    select.appendChild(opt);
  }
  select.value = String(days);
  $('autoCleanHint').textContent = days > 0
    ? `Folders not opened for ${days} days are cleaned automatically when the app starts.`
    : 'Indexes are kept until you clean them here.';

  const folders = s.folders || [];
  $('folderList').innerHTML = folders.length
    ? folders.map((f) =>
        `<div class="folder-row"><div class="folder-name">${escapeHtml(f.scope)}</div>` +
        `<div class="folder-meta">${f.files} files · ${formatRelative(f.last_used)}</div>` +
        `<button class="ghost danger small" data-scope="${escapeHtml(f.scope)}">Clean</button></div>`,
      ).join('')
    : 'No indexed folders.';
}

/* ----------------------------------------------------------------- wiring */
function bindCollapsible(toolId, bodyId, btnId, storageKey, label) {
  const tool = $(toolId), body = $(bodyId), btn = $(btnId);
  if (!tool || !body || !btn) return;
  const apply = (open) => {
    body.hidden = !open;
    btn.textContent = open ? '▾' : '▸';
    btn.setAttribute('aria-expanded', String(open));
    btn.title = `${open ? 'Collapse' : 'Expand'} ${label}`;
    pref(storageKey, open ? '1' : '0');
  };
  apply(pref(storageKey) !== '0');
  tool.querySelector('.tool-head').addEventListener('click', () => apply(body.hidden));
}

function bindModeChip(id, get, set) {
  const btn = $(id);
  if (!btn) return;
  const sync = () => { btn.setAttribute('aria-pressed', String(get())); btn.classList.toggle('on', get()); };
  sync();
  btn.addEventListener('click', () => { set(!get()); sync(); });
}

function initSidebarSplit() {
  const outerSplit = $('outerSplit');
  const sidebar = $('sidebar');
  const backdrop = $('sidebarBackdrop');
  const toggleBtn = $('btnToggleSidebar');
  const collapseBtn = $('btnCollapseSidebar');
  if (!outerSplit || !sidebar) return;

  const MIN_SIDEBAR = 220;
  const MAX_SIDEBAR = 480;
  const DEFAULT_SIDEBAR = 300;
  const clampWidth = (n) => Math.max(MIN_SIDEBAR, Math.min(MAX_SIDEBAR, Math.round(n)));
  const isMobile = () => window.matchMedia('(max-width: 760px)').matches;

  const readSavedWidth = () => {
    const raw = parseInt(pref(KEYS.sidebarWidth) || '', 10);
    return Number.isFinite(raw) ? clampWidth(raw) : DEFAULT_SIDEBAR;
  };

  let collapsed = pref(KEYS.sidebarCollapsed) === '1';
  let mobileOpen = false;
  let saveWidthTimer = null;

  const setToggleAria = (expanded) => {
    if (toggleBtn) {
      toggleBtn.setAttribute('aria-expanded', String(expanded));
      toggleBtn.classList.toggle('active', expanded);
    }
  };

  const applyMobileState = () => {
    sidebar.classList.toggle('mobile-open', mobileOpen);
    if (backdrop) backdrop.hidden = !mobileOpen;
    setToggleAria(mobileOpen);
  };

  const closeMobile = () => {
    if (!mobileOpen) return;
    mobileOpen = false;
    applyMobileState();
  };

  const applyDesktopState = async () => {
    mobileOpen = false;
    sidebar.classList.remove('mobile-open');
    if (backdrop) backdrop.hidden = true;
    outerSplit.classList.toggle('sidebar-collapsed', collapsed);
    setToggleAria(!collapsed);
    await customElements.whenDefined('wa-split-panel');
    if (isMobile()) return;
    if (collapsed) {
      outerSplit.disabled = true;
      outerSplit.positionInPixels = 0;
    } else {
      outerSplit.disabled = false;
      outerSplit.positionInPixels = readSavedWidth();
    }
  };

  const toggleSidebar = () => {
    if (isMobile()) {
      mobileOpen = !mobileOpen;
      applyMobileState();
      return;
    }
    collapsed = !collapsed;
    pref(KEYS.sidebarCollapsed, collapsed ? '1' : '0');
    applyDesktopState();
  };

  toggleBtn?.addEventListener('click', toggleSidebar);
  collapseBtn?.addEventListener('click', () => {
    if (isMobile()) closeMobile();
    else {
      collapsed = true;
      pref(KEYS.sidebarCollapsed, '1');
      applyDesktopState();
    }
  });
  backdrop?.addEventListener('click', closeMobile);

  outerSplit.addEventListener('wa-reposition', () => {
    if (collapsed || outerSplit.disabled || isMobile()) return;
    const px = Number(outerSplit.positionInPixels);
    if (!Number.isFinite(px) || px < MIN_SIDEBAR) return;
    clearTimeout(saveWidthTimer);
    saveWidthTimer = setTimeout(() => {
      pref(KEYS.sidebarWidth, String(clampWidth(px)));
    }, 120);
  });

  document.addEventListener('keydown', (e) => {
    if ((e.ctrlKey || e.metaKey) && !e.shiftKey && !e.altKey && e.key.toLowerCase() === 'b') {
      e.preventDefault();
      toggleSidebar();
    } else if (e.key === 'Escape') {
      closeMobile();
    }
  });

  const mq = window.matchMedia('(max-width: 760px)');
  mq.addEventListener?.('change', () => {
    if (isMobile()) {
      outerSplit.classList.remove('sidebar-collapsed');
      outerSplit.disabled = true;
      applyMobileState();
    } else {
      applyDesktopState();
    }
  });

  if (isMobile()) {
    outerSplit.disabled = true;
    applyMobileState();
  } else {
    applyDesktopState();
  }
}

async function loadModels() {
  const select = $('modelSelect');
  if (!select) return;
  try {
    const res = await api('/api/models');
    const items = Array.isArray(res?.models) ? res.models : [];
    select.innerHTML =
      `<option value="">${escapeHtml(items.length ? `Auto (${formatModelLabel(items[0])})` : 'Auto')}</option>` +
      items.map((id) => `<option value="${escapeHtml(id)}" title="${escapeHtml(id)}">${escapeHtml(formatModelLabel(id))}</option>`).join('');
    selectedModel = items.includes(selectedModel) ? selectedModel : '';
    select.value = selectedModel;
    pref(KEYS.model, selectedModel);
  } catch {}
}

document.addEventListener('DOMContentLoaded', () => {
  const aq = $('aq');
  bindModeChip('btnExternal', () => allowExternal, (on) => { allowExternal = on; pref(KEYS.ext, on ? '1' : '0'); });
  bindModeChip('btnThinking', () => thinkingMode, (on) => { thinkingMode = on; pref(KEYS.think, on ? '1' : '0'); });
  $('modelSelect')?.addEventListener('change', (e) => { selectedModel = e.target.value || ''; pref(KEYS.model, selectedModel); });

  $('composer').addEventListener('submit', (e) => { e.preventDefault(); send(); });
  aq.addEventListener('input', () => autoGrow(aq));
  aq.addEventListener('keydown', (e) => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); send(); } });

  $('btnBrowse').addEventListener('click', (e) => run(e.currentTarget, '', async () => {
    $('state').textContent = 'Select a folder in the dialog…';
    let r;
    try { r = await api('/api/pick-folder', { method: 'POST', body: {} }); } finally { $('state').textContent = ''; }
    if (r?.path && await useFolder(r.path, null)) await syncIndex($('btnSync'));
  }));
  $('btnSync').addEventListener('click', (e) => { e.stopPropagation(); syncIndex(e.currentTarget); });
  $('btnClear').addEventListener('click', (e) => run(e.currentTarget, 'New chat', startNewChat));

  $('workingset').addEventListener('click', async (e) => {
    const openBtn = e.target.closest('.chip-open');
    if (openBtn?.dataset.path) {
      openDocument(openBtn.dataset.path);
      return;
    }
    const btn = e.target.closest('.chip-x');
    if (!btn) return;
    const remaining = workingSet.filter((p) => p !== btn.dataset.path);
    try {
      const r = await api('/api/working-set', { method: 'POST', body: { paths: remaining, conversation_id: conversationId } });
      renderWorkingSet(r.active_docs || remaining);
      status('Unpinned ' + baseName(btn.dataset.path));
    } catch (err) { status(err.message, true); }
  });

  $('sources').addEventListener('click', (e) => {
    const openBtn = e.target.closest('.src-open');
    if (openBtn?.dataset.path) openDocument(openBtn.dataset.path);
  });

  $('msglist').addEventListener('click', (e) => {
    const srcLink = e.target.closest('.src-link[data-path]');
    if (!srcLink) return;
    const page = Number(srcLink.dataset.page) || undefined;
    openDocument(srcLink.dataset.path, { page });
  });

  initViewerUI({
    api,
    status,
    renderMarkdown,
    escapeHtml,
    onActivePathChange: syncViewingHighlight,
  });

  $('sources').addEventListener('change', (e) => {
    const cb = e.target.closest('input[type="checkbox"]');
    if (!cb?.dataset.path) return;
    cb.checked ? excludedSet.delete(cb.dataset.path) : excludedSet.add(cb.dataset.path);
    updateSourceHint();
    clearTimeout(saveTimer);
    saveTimer = setTimeout(saveSelectionNow, 150);
  });
  $('btnAllSrc').addEventListener('click', (e) => run(e.currentTarget, 'All sources on', () => { excludedSet = new Set(); renderSources(); return saveSelectionNow(); }));
  $('btnNoneSrc').addEventListener('click', (e) => run(e.currentTarget, 'No sources selected', () => { excludedSet = new Set(allSources); renderSources(); return saveSelectionNow(); }));

  initSidebarSplit();
  bindCollapsible('sourcesTool', 'sourcesBody', 'btnToggleSrc', KEYS.srcOpen, 'file list');
  bindCollapsible('historyTool', 'historyBody', 'btnToggleHistory', KEYS.histOpen, 'chat history');

  $('historyList').addEventListener('click', async (e) => {
    const menuBtn = e.target.closest('.chat-menu-btn');
    if (menuBtn) { e.stopPropagation(); openChatMenu(menuBtn, menuBtn.closest('.chat-item')); return; }
    const item = e.target.closest('.chat-item');
    if (!item || item.dataset.convId === conversationId) return;
    closeChatMenu();
    abortActiveAsk();
    storeConv(item.dataset.convId);
    await Promise.all([loadState(), loadSession()]);
    await loadHistory();
  });
  $('historyList').addEventListener('scroll', closeChatMenu);
  $('chatMenu')?.addEventListener('click', (e) => { const b = e.target.closest('.chat-menu-item'); if (b) handleChatMenuAction(b.dataset.action); });
  document.addEventListener('click', (e) => { if (!e.target.closest('#chatMenu') && !e.target.closest('.chat-menu-btn')) closeChatMenu(); });
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') {
      $('settingsModal').hidden = true;
      if ($('docModal')) $('docModal').hidden = true;
      if ($('slidesModal')) $('slidesModal').hidden = true;
      closeChatMenu();
    }
  });

  $('btnWriteDoc')?.addEventListener('click', () => openDocumentModal());
  initDocumentsUI({
    api,
    run,
    status,
    downloadFile,
    getSelectedPaths: () => allSources.filter((p) => !excludedSet.has(p)),
    getAllSources: () => [...allSources],
    getSelectedModel: () => selectedModel,
    renderMarkdown,
  });

  $('btnCreateSlides')?.addEventListener('click', () => openSlidesModal());
  initSlidesUI({
    api,
    run,
    status,
    downloadFile,
    getSelectedPaths: () => allSources.filter((p) => !excludedSet.has(p)),
    getAllSources: () => [...allSources],
    getSelectedModel: () => selectedModel,
    escapeHtml,
  });

  $('btnSettings').addEventListener('click', () => {
    $('settingsModal').hidden = false;
    loadProviders(api).catch((e) => status(e.message, true));
    loadSettings().catch((e) => status(e.message, true));
  });
  initProvidersUI({ api, run, status, loadModels, syncIndex });
  $('settingsModal').addEventListener('click', (e) => {
    if (e.target.closest('[data-close]')) { $('settingsModal').hidden = true; return; }
    const btn = e.target.closest('button[data-scope]');
    if (!btn) return;
    const scope = btn.dataset.scope;
    if (confirm(`Remove the search index for this folder?\n\n${scope}\n\nThe files on disk are not touched.`)) {
      run(btn, 'Index cleaned', async () => {
        await api('/api/prune?scope=' + encodeURIComponent(scope), { method: 'POST' });
        await Promise.all([loadSettings(), loadSources()]);
      });
    }
  });
  $('autoCleanDays').addEventListener('change', (e) => api('/api/settings', { method: 'POST', body: { auto_clean_days: Number(e.target.value) } })
    .then(() => loadSettings()).catch((err) => status(err.message, true)));
  $('btnCleanAll').addEventListener('click', (e) => {
    if (!confirm('Remove the search index for ALL indexed folders?\n\nThe files on disk are not touched.')) return;
    run(e.currentTarget, 'All indexes cleaned', async () => {
      const s = await api('/api/settings');
      await Promise.all((s.folders || []).map((f) => api('/api/prune?scope=' + encodeURIComponent(f.scope), { method: 'POST' })));
      await Promise.all([loadSettings(), loadSources()]);
    });
  });

  if (!window.matchMedia?.('(prefers-reduced-motion: reduce)').matches) {
    const skip = ['chip-x', 'mode-chip', 'chat-menu-btn', 'chat-menu-item', 'sidebar-toggle-btn'];
    document.addEventListener('click', (e) => {
      const btn = e.target.closest('button');
      if (!btn || btn.disabled || skip.some((c) => btn.classList.contains(c))) return;
      const r = btn.getBoundingClientRect(), sz = Math.max(r.width, r.height), s = document.createElement('span');
      s.className = 'ripple';
      s.style.width = s.style.height = `${sz}px`;
      s.style.left = `${e.clientX - r.left - sz / 2}px`;
      s.style.top = `${e.clientY - r.top - sz / 2}px`;
      btn.appendChild(s);
      s.addEventListener('animationend', () => s.remove(), { once: true });
      setTimeout(() => s.remove(), 600);
    });
  }

  (async () => {
    try {
      await ensureConversation();
      await loadState();
      await Promise.all([loadSources(), loadSession(), loadHistory(), loadModels()]);
    } catch (e) { status(e.message, true); }
  })();
});
