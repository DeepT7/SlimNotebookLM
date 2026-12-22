import { useEffect, useRef, useState } from 'react';
import { Check, ChevronDown, ChevronRight, Copy, FileText, MoreVertical, PanelLeft, Pencil, Pin, Presentation, RefreshCw, Settings, Trash2 } from 'lucide-react';
import { KEYS, baseName, copyTextToClipboard, formatChatTime, pref } from '../api';
import type { Conversation, IndexFailure, StatusFn } from '../types';

interface Props {
  width: number; collapsed: boolean; mobileOpen: boolean;
  onCollapse: () => void; onCloseMobile: () => void;
  folderStatus: string; browsing: boolean; syncing: boolean;
  onBrowse: () => void; onSync: () => void;
  allSources: string[]; excludedSet: Set<string>; activeViewerPath: string; failures: IndexFailure[];
  onToggleSource: (path: string, checked: boolean) => void;
  onSelectAllSources: () => void; onSelectNoSources: () => void;
  onOpenDocument: (path: string, page?: number) => void;
  conversations: Conversation[]; activeConversationId: string;
  onSelectConversation: (id: string) => void;
  onPinConversation: (id: string, pinned: boolean) => void;
  onRenameConversation: (id: string, title: string) => void;
  onDeleteConversation: (id: string) => void;
  onOpenSettings: () => void;
  status: StatusFn;
  sidebarMode?: boolean;
  onApplyScopePath: (path: string) => void;
  onOpenWriteDoc?: () => void;
  onOpenSlides?: () => void;
}

interface MenuState { convId: string; pinned: boolean; title: string; left: number; top: number; }

export function Sidebar(p: Props) {
  const [srcOpen, setSrcOpen] = useState(() => pref(KEYS.srcOpen) !== '0');
  const [histOpen, setHistOpen] = useState(() => pref(KEYS.histOpen) !== '0');
  const [menu, setMenu] = useState<MenuState | null>(null);
  const [copiedPath, setCopiedPath] = useState<string | null>(null);
  const [folderInput, setFolderInput] = useState('');
  const copyTimerRef = useRef<number | null>(null);

  const handleCopyName = async (path: string) => {
    const name = baseName(path);
    const ok = await copyTextToClipboard(name);
    if (!ok) { p.status('Could not copy filename', true); return; }
    if (copyTimerRef.current) window.clearTimeout(copyTimerRef.current);
    setCopiedPath(path);
    p.status(`Copied "${name}"`);
    copyTimerRef.current = window.setTimeout(() => setCopiedPath(null), 1500);
  };

  useEffect(() => {
    if (!menu) return;
    const onClick = (e: MouseEvent) => {
      const t = e.target as HTMLElement | null;
      if (!t?.closest('#chatMenu') && !t?.closest('.chat-menu-btn')) setMenu(null);
    };
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') setMenu(null); };
    document.addEventListener('click', onClick);
    document.addEventListener('keydown', onKey);
    return () => { document.removeEventListener('click', onClick); document.removeEventListener('keydown', onKey); };
  }, [menu]);

  const toggle = (key: string, setter: React.Dispatch<React.SetStateAction<boolean>>) =>
    setter((prev) => { pref(key, !prev ? '1' : '0'); return !prev; });

  const total = p.allSources.length;
  const activeCount = total - p.excludedSet.size;
  const srcHint = !total ? '' : activeCount === 0 ? `0/${total} selected · No-Context mode` : `${activeCount}/${total} selected`;
  const visibleConvs = p.conversations.filter((c) => (c.messages || 0) > 0 || c.conversation_id === p.activeConversationId);

  const openMenu = (e: React.MouseEvent<HTMLButtonElement>, c: Conversation) => {
    e.stopPropagation();
    if (menu?.convId === c.conversation_id) { setMenu(null); return; }
    const r = e.currentTarget.getBoundingClientRect();
    setMenu({
      convId: c.conversation_id, pinned: Boolean(c.pinned), title: c.title || 'New chat',
      left: Math.max(8, Math.min(r.right + 6, window.innerWidth - 168)),
      top: Math.max(8, Math.min(r.bottom + 4, window.innerHeight - 128)),
    });
  };

  const act = (action: 'pin' | 'rename' | 'remove') => {
    if (!menu) return;
    const { convId, pinned, title } = menu;
    setMenu(null);
    if (action === 'pin') p.onPinConversation(convId, !pinned);
    else if (action === 'rename') {
      const next = window.prompt('Rename chat (leave blank to restore auto title):', title);
      if (next !== null) p.onRenameConversation(convId, next.trim());
    } else p.onDeleteConversation(convId);
  };

  return (
    <>
      <aside className={`sidebar${p.collapsed ? ' is-collapsed' : ''}${p.mobileOpen ? ' mobile-open' : ''}`} style={{ width: `${p.width}px` }}>
        <div className="brand">
          <span className="brand-main"><img src="/static/assets/logo.svg" alt="" className="brand-logo" /><span>SlimNotebookLM</span></span>
          <button type="button" className="sidebar-toggle-btn" aria-label="Collapse sidebar" title="Collapse sidebar (Ctrl+B)" onClick={p.onCollapse}><PanelLeft size={17} /></button>
        </div>

        <div className="side-scroll">
          <section className="tool tool-folder">
            <div className="tool-head">
              <h2>Folder</h2>
              <button type="button" className={`small${p.browsing ? ' loading' : ''}`} disabled={p.browsing} onClick={p.onBrowse}>Browse</button>
            </div>
            <form
              className="folder-path-form"
              onSubmit={(e) => {
                e.preventDefault();
                const val = folderInput.trim();
                if (!val || p.browsing) return;
                setFolderInput('');
                p.onApplyScopePath(val);
              }}
            >
              <input
                type="text"
                value={folderInput}
                disabled={p.browsing}
                placeholder="Paste folder path…"
                aria-label="Folder path"
                onChange={(e) => setFolderInput(e.target.value)}
              />
            </form>
            {p.folderStatus && <div id="state" className="muted">{p.folderStatus}</div>}
          </section>

          <section className="tool">
            <div className="tool-head" onClick={() => toggle(KEYS.srcOpen, setSrcOpen)}>
              <h2>Sources</h2>
              <div className="tool-actions">
                <button type="button" className={`tool-icon${p.syncing ? ' loading' : ''}`} disabled={p.syncing} aria-label="Resync folder index" title="Resync folder index" onClick={(e) => { e.stopPropagation(); p.onSync(); }}>
                  <RefreshCw size={14} className={p.syncing ? 'spin' : ''} />
                </button>
                <button type="button" className="tool-toggle" aria-expanded={srcOpen} title={`${srcOpen ? 'Collapse' : 'Expand'} file list`}>
                  {srcOpen ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
                </button>
              </div>
            </div>
            {srcOpen && (
              <div>
                <div className="row">
                  <button type="button" className="ghost" onClick={p.onSelectAllSources}>All</button>
                  <button type="button" className="ghost" onClick={p.onSelectNoSources}>None</button>
                </div>
                {srcHint && <div className="muted src-hint">{srcHint}</div>}
                <div className="sources-list">
                  {p.allSources.length ? p.allSources.map((path) => (
                    <div key={path} className={`src-item${p.activeViewerPath === path ? ' viewing' : ''}`}>
                      <input type="checkbox" checked={!p.excludedSet.has(path)} aria-label={`Include ${baseName(path)}`} onChange={(e) => p.onToggleSource(path, e.target.checked)} />
                      <button type="button" className="src-open" title={`View ${path}`} onClick={() => p.onOpenDocument(path)}>{baseName(path)}</button>
                      <button
                        type="button"
                        className={`src-copy-btn${copiedPath === path ? ' copied' : ''}`}
                        title={copiedPath === path ? 'Copied' : `Copy "${baseName(path)}"`}
                        aria-label={`Copy filename ${baseName(path)}`}
                        onClick={(e) => { e.stopPropagation(); void handleCopyName(path); }}
                      >
                        {copiedPath === path ? <Check size={13} /> : <Copy size={13} />}
                      </button>
                    </div>
                  )) : <div className="muted">No indexed files. Pick a folder and resync.</div>}
                </div>
                {p.failures.length > 0 && (
                  <div className="failures">
                    <div className="failures-head">{p.failures.length} {p.failures.length === 1 ? 'file' : 'files'} could not be indexed</div>
                    {p.failures.map((f) => (
                      <div key={f.rel_path} className="fail-item">
                        <span className="fail-name" title={f.rel_path}>{baseName(f.rel_path)}</span>
                        <span className="fail-msg">{f.error || 'unknown error'}</span>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            )}
          </section>

          <section className="tool">
            <div className="tool-head" onClick={() => toggle(KEYS.histOpen, setHistOpen)}>
              <h2>Chats</h2>
              <button type="button" className="tool-toggle" aria-expanded={histOpen} title={`${histOpen ? 'Collapse' : 'Expand'} chat history`}>
                {histOpen ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
              </button>
            </div>
            {histOpen && (
              <div className="history-list" onScroll={() => setMenu(null)}>
                {visibleConvs.length ? visibleConvs.map((c) => {
                  const title = c.title || 'New chat';
                  const count = c.messages || 0;
                  const when = formatChatTime(c.updated_at);
                  const active = c.conversation_id === p.activeConversationId;
                  return (
                    <div key={c.conversation_id} className={`chat-item${active ? ' active' : ''}${menu?.convId === c.conversation_id ? ' menu-open' : ''}`} onClick={() => !active && p.onSelectConversation(c.conversation_id)}>
                      <div className="chat-main">
                        <div className="chat-title-row">
                          {c.pinned && <Pin size={12} className="chat-pin-icon" />}
                          <div className="chat-title" title={title}>{title}</div>
                        </div>
                        <div className="chat-meta">{count} msg{count === 1 ? '' : 's'}{when ? ` · ${when}` : ''}</div>
                      </div>
                      <button type="button" className="chat-menu-btn" title="Chat options" aria-label="Chat options" aria-haspopup="menu" onClick={(e) => openMenu(e, c)}>
                        <MoreVertical size={15} />
                      </button>
                    </div>
                  );
                }) : <div className="muted">No past chats yet.</div>}
              </div>
            )}
          </section>
        </div>

        {p.sidebarMode && (
          <div className="sidebar-quick-actions">
            <button type="button" className="ghost" onClick={() => { p.onCloseMobile(); p.onOpenWriteDoc?.(); }}>
              <FileText size={14} /><span>Write Doc</span>
            </button>
            <button type="button" className="ghost" onClick={() => { p.onCloseMobile(); p.onOpenSlides?.(); }}>
              <Presentation size={14} /><span>Slides</span>
            </button>
          </div>
        )}

        <button type="button" className="ghost settings-btn" aria-haspopup="dialog" onClick={p.onOpenSettings}>
          <Settings size={16} /><span>Settings</span>
        </button>
      </aside>

      {p.mobileOpen && <div className="sidebar-backdrop" onClick={p.onCloseMobile} />}

      {menu && (
        <div id="chatMenu" className="chat-menu" role="menu" style={{ left: `${menu.left}px`, top: `${menu.top}px` }}>
          <button type="button" className="chat-menu-item" role="menuitem" onClick={() => act('pin')}><Pin size={14} className="menu-icon" /><span>{menu.pinned ? 'Unpin' : 'Pin'}</span></button>
          <button type="button" className="chat-menu-item" role="menuitem" onClick={() => act('rename')}><Pencil size={14} className="menu-icon" /><span>Rename</span></button>
          <button type="button" className="chat-menu-item danger" role="menuitem" onClick={() => act('remove')}><Trash2 size={14} className="menu-icon" /><span>Remove</span></button>
        </div>
      )}
    </>
  );
}
