import { useCallback, useEffect, useRef, useState } from 'react';
import { FolderOpen } from 'lucide-react';
import { KEYS, api, baseName, errMsg, getDesktopBridge, isSidebarModeQuery, pref, streamAsk } from './api';
import { ChatPane } from './components/ChatPane';
import { DocViewer } from './components/DocViewer';
import { DocumentsModal } from './components/DocumentsModal';
import { SettingsModal } from './components/SettingsModal';
import { Sidebar } from './components/Sidebar';
import { SlidesModal } from './components/SlidesModal';
import { Toast } from './components/Toast';
import type { ChatMessage, Conversation, ExternalSource, IndexFailure, SourceRef } from './types';

const clamp = (n: number, lo: number, hi: number) => Math.max(lo, Math.min(hi, Math.round(n)));
const readNum = (k: string, lo: number, hi: number, fallback: number) => {
  const n = parseInt(pref(k) || '', 10);
  return Number.isFinite(n) && n >= lo ? clamp(n, lo, hi) : fallback;
};

let msgCounter = 0;
const nextId = () => `m-${Date.now()}-${++msgCounter}`;

export function App() {
  const [conversationId, setConversationId] = useState(() => pref(KEYS.conv) || '');
  const [allowExternal, setAllowExternal] = useState(() => pref(KEYS.ext) === '1');
  const [thinkingMode, setThinkingMode] = useState(() => pref(KEYS.think) === '1');
  const [selectedModel, setSelectedModel] = useState(() => pref(KEYS.model) || '');
  const [models, setModels] = useState<string[]>([]);

  const [workingSet, setWorkingSet] = useState<string[]>([]);
  const [allSources, setAllSources] = useState<string[]>([]);
  const [excludedSet, setExcludedSet] = useState<Set<string>>(new Set());
  const [failures, setFailures] = useState<IndexFailure[]>([]);
  const [conversations, setConversations] = useState<Conversation[]>([]);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [folderStatus, setFolderStatus] = useState('');
  const [scopePath, setScopePath] = useState('');
  const [sidebarMode] = useState(() => isSidebarModeQuery());
  const [onTop, setOnTop] = useState(false);
  const [hasDesktopPin, setHasDesktopPin] = useState(false);
  const [isDragOver, setIsDragOver] = useState(false);
  const [browsing, setBrowsing] = useState(false);
  const [syncing, setSyncing] = useState(false);
  const [isSending, setIsSending] = useState(false);

  const [sidebarWidth, setSidebarWidth] = useState(() => readNum(KEYS.sidebarWidth, 220, 480, 300));
  const [sidebarCollapsed, setSidebarCollapsed] = useState(() => isSidebarModeQuery() || pref(KEYS.sidebarCollapsed) === '1');
  const [mobileSidebarOpen, setMobileSidebarOpen] = useState(false);
  const [viewerPath, setViewerPath] = useState('');
  const [viewerPageReq, setViewerPageReq] = useState<{ page?: number; seq: number } | null>(null);
  const [viewerWidth, setViewerWidth] = useState(() =>
    readNum(KEYS.viewerWidth, 320, Math.floor(window.innerWidth * 0.72), clamp(window.innerWidth * 0.42, 320, Math.floor(window.innerWidth * 0.72))),
  );
  const [dragging, setDragging] = useState(false);

  const [settingsOpen, setSettingsOpen] = useState(false);
  const [docModalOpen, setDocModalOpen] = useState(false);
  const [slidesModalOpen, setSlidesModalOpen] = useState(false);
  const [toast, setToast] = useState({ message: '', isError: false, visible: false });

  const toastTimer = useRef<number | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const pollingRef = useRef<Set<string>>(new Set());
  const saveSelTimer = useRef<number | null>(null);
  const convIdRef = useRef(conversationId);
  const pageSeqRef = useRef(0);
  const dragDepthRef = useRef(0);
  const internalDragRef = useRef(false);
  convIdRef.current = conversationId;

  const isDrawerMode = useCallback(
    () => sidebarMode || window.matchMedia('(max-width: 760px)').matches,
    [sidebarMode],
  );

  const status = useCallback((message: string, isError = false) => {
    setToast({ message, isError, visible: true });
    if (toastTimer.current) window.clearTimeout(toastTimer.current);
    toastTimer.current = window.setTimeout(() => setToast((p) => ({ ...p, visible: false })), 2400);
  }, []);

  const safeRun = useCallback(async (fn: () => Promise<void>, okMsg?: string) => {
    try { await fn(); if (okMsg) status(okMsg); } catch (e) { status(errMsg(e), true); }
  }, [status]);

  const storeConv = useCallback((id: string) => { convIdRef.current = id; setConversationId(id); pref(KEYS.conv, id); }, []);

  const ensureConversation = useCallback(async () => {
    if (convIdRef.current) return convIdRef.current;
    const r = await api<{ conversation_id: string }>('/api/conversation/new', { method: 'POST', body: {} });
    storeConv(r.conversation_id);
    return r.conversation_id;
  }, [storeConv]);

  const abortAsk = useCallback(() => { abortRef.current?.abort(); abortRef.current = null; setIsSending(false); }, []);

  const loadState = useCallback(async (cid?: string) => {
    const s = await api<{ scope?: string; active_docs?: string[]; excluded_docs?: string[] }>('/api/state?conversation_id=' + encodeURIComponent(cid ?? convIdRef.current));
    setScopePath(s.scope || '');
    setFolderStatus('scope: ' + (s.scope || '(none)'));
    setWorkingSet(Array.isArray(s.active_docs) ? s.active_docs : []);
    setExcludedSet(new Set(s.excluded_docs || []));
  }, []);

  const loadSources = useCallback(async () => {
    const [srcRes, failRes] = await Promise.allSettled([api<{ path?: string }[]>('/api/sources'), api<IndexFailure[]>('/api/index/failures')]);
    const list = srcRes.status === 'fulfilled' ? (srcRes.value || []).map((s) => s.path || '').filter(Boolean) : [];
    setAllSources(list);
    setExcludedSet((prev) => new Set([...prev].filter((p) => list.includes(p))));
    setFailures(failRes.status === 'fulfilled' ? failRes.value || [] : []);
  }, []);

  const loadSession = useCallback(async (cid?: string) => {
    try {
      const s = await api<{ role: 'user' | 'assistant'; content: string; sources?: SourceRef[]; external_sources?: ExternalSource[] }[]>('/api/session?conversation_id=' + encodeURIComponent(cid ?? convIdRef.current));
      setMessages(Array.isArray(s) ? s.map((m) => ({ id: nextId(), role: m.role, content: m.content, sources: m.sources, external_sources: m.external_sources })) : []);
    } catch { setMessages([]); }
  }, []);

  const loadHistory = useCallback(async () => {
    try { setConversations((await api<Conversation[]>('/api/conversations')) || []); } catch { setConversations([]); }
  }, []);

  const loadModels = useCallback(async () => {
    try {
      const items = (await api<{ models?: string[] }>('/api/models'))?.models || [];
      setModels(items);
      setSelectedModel((prev) => { const next = items.includes(prev) ? prev : ''; pref(KEYS.model, next); return next; });
    } catch { /* ignore */ }
  }, []);

  useEffect(() => {
    void safeRun(async () => {
      const cid = await ensureConversation();
      await loadState(cid);
      await Promise.all([loadSources(), loadSession(cid), loadHistory(), loadModels()]);
    });
  }, [ensureConversation, loadHistory, loadModels, loadSession, loadSources, loadState, safeRun]);

  useEffect(() => {
    const syncBridge = () => {
      const bridge = getDesktopBridge();
      if (!bridge) return;
      setHasDesktopPin(Boolean(bridge.toggle_on_top));
      bridge.get_state?.().then((st) => {
        if (typeof st?.on_top === 'boolean') setOnTop(st.on_top);
      }).catch(() => null);
    };
    syncBridge();
    window.addEventListener('pywebviewready', syncBridge);
    return () => window.removeEventListener('pywebviewready', syncBridge);
  }, []);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && !e.shiftKey && !e.altKey && e.key.toLowerCase() === 'b') {
        e.preventDefault();
        if (isDrawerMode()) setMobileSidebarOpen((v) => !v);
        else setSidebarCollapsed((p) => { pref(KEYS.sidebarCollapsed, !p ? '1' : '0'); return !p; });
      } else if (e.key === 'Escape') {
        setSettingsOpen(false); setDocModalOpen(false); setSlidesModalOpen(false); setMobileSidebarOpen(false);
      }
    };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [isDrawerMode]);

  const startDrag = (target: 'sidebar' | 'viewer') => (e: React.PointerEvent<HTMLDivElement>) => {
    e.preventDefault(); setDragging(true);
    const onMove = (ev: PointerEvent) => {
      if (target === 'sidebar') {
        const next = clamp(ev.clientX, 220, 480);
        setSidebarWidth(next); pref(KEYS.sidebarWidth, String(next));
      } else {
        const next = clamp(window.innerWidth - ev.clientX, 320, Math.max(320, Math.floor(window.innerWidth * 0.72)));
        setViewerWidth(next); pref(KEYS.viewerWidth, String(next));
      }
    };
    const onUp = () => { setDragging(false); window.removeEventListener('pointermove', onMove); window.removeEventListener('pointerup', onUp); };
    window.addEventListener('pointermove', onMove);
    window.addEventListener('pointerup', onUp);
  };

  const openDocument = useCallback((path: string, page?: number) => {
    const clean = String(path || '').trim();
    if (clean) { setViewerPath(clean); setViewerPageReq({ page, seq: ++pageSeqRef.current }); }
  }, []);

  const pollIndexJob = useCallback(async (jobId: string) => {
    if (pollingRef.current.has(jobId)) return;
    pollingRef.current.add(jobId);
    setFolderStatus('Indexing…');
    let lastDone = 0, refreshing = false, errs = 0;
    try {
      let job: { status?: string; error?: string; progress?: { done?: number; total?: number; current?: string }; result?: { failed?: Record<string, unknown> } } | null = null;
      for (;;) {
        await new Promise((r) => setTimeout(r, 1000));
        try { job = await api('/api/job/' + encodeURIComponent(jobId)); errs = 0; }
        catch { if (++errs >= 3) { job = null; break; } continue; }
        const p = job?.progress;
        if (p?.total) {
          setFolderStatus(`Indexing ${p.done}/${p.total}${p.current ? ` (${p.current})` : ''}…`);
          if ((p.done || 0) > lastDone && !refreshing) {
            lastDone = p.done || 0; refreshing = true;
            loadSources().catch(() => null).finally(() => { refreshing = false; });
          }
        }
        if (!job || job.status === 'done' || job.status === 'error') break;
      }
      if (!job || job.status === 'error') { status(job?.error || 'Index failed', true); setFolderStatus(''); return; }
      await loadSources();
      const failed = job.result?.failed ? Object.keys(job.result.failed).length : 0;
      setFolderStatus(failed ? `Index updated · ${failed} ${failed === 1 ? 'file' : 'files'} skipped (see Sources)` : 'Index updated');
      if (failed) status(`${failed} ${failed === 1 ? 'file' : 'files'} could not be indexed`, true);
    } finally { pollingRef.current.delete(jobId); }
  }, [loadSources, status]);

  const handleSync = useCallback(async () => {
    setSyncing(true);
    await safeRun(async () => {
      const r = await api<{ job_id?: string }>('/api/sync', { method: 'POST', body: {} });
      if (r?.job_id) void pollIndexJob(r.job_id); else await loadSources();
    }, 'Indexing started');
    setSyncing(false);
  }, [loadSources, pollIndexJob, safeRun]);

  const applyScope = useCallback(async (rawPath: string, manageBusy = true) => {
    const clean = rawPath.trim();
    if (!clean) return;
    if (manageBusy) setBrowsing(true);
    try {
      abortAsk();
      setViewerPath('');
      await api('/api/scope', { method: 'POST', body: { path: clean, conversation_id: convIdRef.current } });
      setWorkingSet([]);
      setMessages([]);
      await loadState();
      await Promise.all([loadSources(), loadSession(), loadHistory()]);
      status('Folder selected');
      await handleSync();
    } catch (e) {
      const msg = errMsg(e, 'Folder not found');
      setFolderStatus(msg);
      status(msg, true);
    } finally {
      if (manageBusy) setBrowsing(false);
    }
  }, [abortAsk, handleSync, loadHistory, loadSession, loadSources, loadState, status]);

  const handleBrowse = async () => {
    setBrowsing(true); setFolderStatus('Select a folder in the dialog…');
    try {
      const r = await api<{ path?: string }>('/api/pick-folder', { method: 'POST', body: {} });
      setFolderStatus('');
      if (!r?.path) return;
      await applyScope(r.path, false);
    } catch (e) { const msg = errMsg(e, 'Folder not found'); setFolderStatus(msg); status(msg, true); }
    finally { setBrowsing(false); }
  };

  useEffect(() => {
    const onDragStart = () => { internalDragRef.current = true; };
    const onDragEnd = () => {
      internalDragRef.current = false;
      dragDepthRef.current = 0;
      setIsDragOver(false);
    };
    const onDragEnter = (e: DragEvent) => {
      if (internalDragRef.current || !e.dataTransfer?.types?.length) return;
      e.preventDefault();
      dragDepthRef.current += 1;
      setIsDragOver(true);
    };
    const onDragOver = (e: DragEvent) => {
      if (internalDragRef.current || !e.dataTransfer?.types?.length) return;
      e.preventDefault();
    };
    const onDragLeave = () => {
      if (internalDragRef.current) return;
      dragDepthRef.current -= 1;
      if (dragDepthRef.current <= 0) {
        dragDepthRef.current = 0;
        setIsDragOver(false);
      }
    };
    const onDrop = (e: DragEvent) => {
      if (internalDragRef.current) {
        internalDragRef.current = false;
        return;
      }
      e.preventDefault();
      dragDepthRef.current = 0;
      setIsDragOver(false);
      const firstFile = e.dataTransfer?.files?.[0] as (File & { pywebviewFullPath?: string }) | undefined;
      const filePath = firstFile?.pywebviewFullPath?.trim();
      const textPath = e.dataTransfer?.getData('text/plain')?.trim();
      const candidate = filePath || textPath;
      if (candidate) {
        void applyScope(candidate);
      } else if (e.dataTransfer?.files?.length) {
        status('Browser hides local paths — use Browse or paste the folder path', true);
      }
    };
    window.addEventListener('dragstart', onDragStart);
    window.addEventListener('dragend', onDragEnd);
    window.addEventListener('dragenter', onDragEnter);
    window.addEventListener('dragover', onDragOver);
    window.addEventListener('dragleave', onDragLeave);
    window.addEventListener('drop', onDrop);
    return () => {
      window.removeEventListener('dragstart', onDragStart);
      window.removeEventListener('dragend', onDragEnd);
      window.removeEventListener('dragenter', onDragEnter);
      window.removeEventListener('dragover', onDragOver);
      window.removeEventListener('dragleave', onDragLeave);
      window.removeEventListener('drop', onDrop);
    };
  }, [applyScope, status]);

  const handleToggleOnTop = useCallback(() => {
    const bridge = getDesktopBridge();
    if (!bridge?.toggle_on_top) return;
    bridge.toggle_on_top()
      .then((val) => {
        setOnTop(Boolean(val));
        status(val ? 'Always on top enabled' : 'Always on top disabled');
      })
      .catch((e) => status(errMsg(e), true));
  }, [status]);

  const handleOpenFull = useCallback(() => {
    const bridge = getDesktopBridge();
    if (bridge?.open_full) {
      void bridge.open_full();
    } else {
      window.open(window.location.origin + '/', '_blank', 'noopener,noreferrer');
    }
  }, []);

  const persistSel = useCallback((paths: string[]) => safeRun(async () => { await api('/api/selection', { method: 'POST', body: { paths } }); }), [safeRun]);

  const handleNewChat = useCallback(() =>
    safeRun(async () => {
      abortAsk();
      const r = await api<{ conversation_id: string }>('/api/conversation/new', { method: 'POST', body: {} });
      storeConv(r.conversation_id); setWorkingSet([]); setMessages([]);
      await Promise.all([loadState(r.conversation_id), loadHistory()]);
    }, 'New chat'),
  [abortAsk, loadHistory, loadState, safeRun, storeConv]);

  const handleSend = async (query: string) => {
    if (isSending) return;
    const controller = new AbortController();
    abortRef.current = controller; setIsSending(true);
    const thinkingId = nextId();
    setMessages((p) => [...p, { id: nextId(), role: 'user', content: query }, { id: thinkingId, role: 'assistant', content: 'Processing…', thinking: true }]);
    try {
      const cid = await ensureConversation();
      if (controller.signal.aborted) return;
      let result: Record<string, unknown> | null = null;
      let streamError = '';
      await streamAsk(
        { query, use_selection: true, conversation_id: cid, allow_external: allowExternal, thinking: thinkingMode, model: selectedModel || null },
        (ev, data) => {
          if (ev === 'status' && typeof data.message === 'string' && data.message) {
            setMessages((p) => p.map((m) => (m.id === thinkingId ? { ...m, content: data.message as string } : m)));
          } else if (ev === 'done') result = data;
          else if (ev === 'error') streamError = typeof data.message === 'string' ? data.message : 'request failed';
        },
        controller.signal,
      );
      if (controller.signal.aborted) { setMessages((p) => p.filter((m) => m.id !== thinkingId)); return; }
      if (result) {
        const res = result as { answer?: string; sources?: SourceRef[]; external_sources?: ExternalSource[]; working_set?: string[] };
        setMessages((p) => p.map((m) => (m.id === thinkingId ? { id: thinkingId, role: 'assistant', content: res.answer || '(no answer)', sources: res.sources || [], external_sources: res.external_sources || [] } : m)));
        if (res.working_set) setWorkingSet(res.working_set);
        loadHistory().catch(() => null);
        status('Answer ready');
      } else {
        setMessages((p) => p.map((m) => (m.id === thinkingId ? { ...m, thinking: false, content: 'Error: ' + (streamError || 'stream ended before the answer') } : m)));
        status(streamError || 'request failed', true);
      }
    } catch (e) {
      if ((e as { name?: string })?.name === 'AbortError') { setMessages((p) => p.filter((m) => m.id !== thinkingId)); return; }
      const msg = errMsg(e, 'request failed');
      setMessages((p) => p.map((m) => (m.id === thinkingId ? { ...m, thinking: false, content: 'Error: ' + msg } : m)));
      status(msg, true);
    } finally {
      if (abortRef.current === controller) { abortRef.current = null; setIsSending(false); }
    }
  };

  const selectedPaths = allSources.filter((p) => !excludedSet.has(p));

  return (
    <div className={`app${sidebarMode ? ' sidebar-mode' : ''}${dragging ? ' is-resizing' : ''}`}>
      <Sidebar
        width={sidebarWidth} collapsed={sidebarCollapsed} mobileOpen={mobileSidebarOpen}
        onCollapse={() => isDrawerMode() ? setMobileSidebarOpen(false) : (setSidebarCollapsed(true), pref(KEYS.sidebarCollapsed, '1'))}
        onCloseMobile={() => setMobileSidebarOpen(false)}
        folderStatus={folderStatus} browsing={browsing} syncing={syncing}
        onBrowse={() => void handleBrowse()} onSync={() => void handleSync()}
        sidebarMode={sidebarMode}
        onApplyScopePath={(path) => { setMobileSidebarOpen(false); void applyScope(path); }}
        onOpenWriteDoc={() => setDocModalOpen(true)}
        onOpenSlides={() => setSlidesModalOpen(true)}
        allSources={allSources} excludedSet={excludedSet} activeViewerPath={viewerPath} failures={failures}
        onToggleSource={(path, checked) => setExcludedSet((prev) => {
          const next = new Set(prev);
          checked ? next.delete(path) : next.add(path);
          if (saveSelTimer.current) window.clearTimeout(saveSelTimer.current);
          const arr = Array.from(next);
          saveSelTimer.current = window.setTimeout(() => void persistSel(arr), 150);
          return next;
        })}
        onSelectAllSources={() => { setExcludedSet(new Set()); void persistSel([]); status('All sources on'); }}
        onSelectNoSources={() => { setExcludedSet(new Set(allSources)); void persistSel([...allSources]); status('No sources selected'); }}
        onOpenDocument={openDocument}
        conversations={conversations} activeConversationId={conversationId}
        onSelectConversation={async (cid) => { abortAsk(); storeConv(cid); await Promise.all([loadState(cid), loadSession(cid)]); await loadHistory(); }}
        onPinConversation={(cid, pinned) => void safeRun(async () => { await api('/api/conversation/' + encodeURIComponent(cid), { method: 'PATCH', body: { pinned } }); await loadHistory(); }, pinned ? 'Chat pinned' : 'Chat unpinned')}
        onRenameConversation={(cid, title) => void safeRun(async () => { await api('/api/conversation/' + encodeURIComponent(cid), { method: 'PATCH', body: { title } }); await loadHistory(); }, 'Chat renamed')}
        onDeleteConversation={(cid) => void safeRun(async () => { await api('/api/conversation/' + encodeURIComponent(cid), { method: 'DELETE' }); cid === convIdRef.current ? await handleNewChat() : await loadHistory(); }, 'Chat removed')}
        onOpenSettings={() => setSettingsOpen(true)}
        status={status}
      />

      {!sidebarCollapsed && <div className="split-divider sidebar-divider" role="separator" aria-orientation="vertical" onPointerDown={startDrag('sidebar')} />}

      <div className="workspace">
        <ChatPane
          sidebarCollapsed={sidebarCollapsed}
          onToggleSidebar={() => isDrawerMode() ? setMobileSidebarOpen((v) => !v) : setSidebarCollapsed((p) => { pref(KEYS.sidebarCollapsed, !p ? '1' : '0'); return !p; })}
          workingSet={workingSet}
          onUnpinDoc={(path) => void safeRun(async () => {
            const rest = workingSet.filter((x) => x !== path);
            const r = await api<{ active_docs?: string[] }>('/api/working-set', { method: 'POST', body: { paths: rest, conversation_id: convIdRef.current } });
            setWorkingSet(r.active_docs || rest);
          }, 'Unpinned ' + baseName(path))}
          onOpenDocument={openDocument}
          onOpenWriteDoc={() => setDocModalOpen(true)}
          onOpenSlides={() => setSlidesModalOpen(true)}
          onNewChat={() => void handleNewChat()}
          messages={messages} isSending={isSending} onSend={(q) => void handleSend(q)}
          allowExternal={allowExternal} onToggleExternal={() => setAllowExternal((p) => { pref(KEYS.ext, !p ? '1' : '0'); return !p; })}
          thinkingMode={thinkingMode} onToggleThinking={() => setThinkingMode((p) => { pref(KEYS.think, !p ? '1' : '0'); return !p; })}
          models={models} selectedModel={selectedModel} onSelectModel={(m) => { setSelectedModel(m); pref(KEYS.model, m); }}
          status={status}
          sidebarMode={sidebarMode}
          scopePath={scopePath}
          browsing={browsing}
          syncing={syncing}
          onBrowse={() => void handleBrowse()}
          onSync={() => void handleSync()}
          onTop={onTop}
          hasDesktopPin={hasDesktopPin}
          onToggleOnTop={handleToggleOnTop}
          onOpenFull={handleOpenFull}
        />

        {viewerPath && (
          <>
            <div className="split-divider viewer-divider" role="separator" aria-orientation="vertical" onPointerDown={startDrag('viewer')} />
            <DocViewer path={viewerPath} pageRequest={viewerPageReq} width={viewerWidth} onClose={() => setViewerPath('')} status={status} />
          </>
        )}
      </div>

      <SettingsModal open={settingsOpen} onClose={() => setSettingsOpen(false)} status={status} onModelsChanged={() => void loadModels()} onSourcesChanged={() => void loadSources()} onSyncNow={() => void handleSync()} />
      <DocumentsModal open={docModalOpen} onClose={() => setDocModalOpen(false)} allSources={allSources} selectedPaths={selectedPaths} selectedModel={selectedModel} status={status} />
      <SlidesModal open={slidesModalOpen} onClose={() => setSlidesModalOpen(false)} allSources={allSources} selectedPaths={selectedPaths} selectedModel={selectedModel} status={status} />
      <Toast message={toast.message} isError={toast.isError} visible={toast.visible} />
      {isDragOver && (
        <div className="drop-overlay" aria-hidden="true">
          <div className="drop-overlay-card">
            <FolderOpen size={30} />
            <div className="drop-overlay-title">Drop folder path to switch workspace</div>
            <div className="drop-overlay-sub">Release to load and index documents</div>
          </div>
        </div>
      )}
    </div>
  );
}
