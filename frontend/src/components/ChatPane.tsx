import { useEffect, useRef, useState } from 'react';
import { ArrowUp, Check, Copy, FileText, FolderOpen, Globe, Maximize2, PanelLeft, Pin, PinOff, Presentation, RefreshCw, Sparkles, SquarePen, X } from 'lucide-react';
import { baseName, copyTextToClipboard, formatModelLabel } from '../api';
import type { ChatMessage, ExternalSource, SourceRef, StatusFn } from '../types';
import { MarkdownView } from './MarkdownView';

interface Props {
  sidebarCollapsed: boolean; onToggleSidebar: () => void;
  workingSet: string[]; onUnpinDoc: (path: string) => void;
  onOpenDocument: (path: string, page?: number) => void;
  onOpenWriteDoc: () => void; onOpenSlides: () => void; onNewChat: () => void;
  messages: ChatMessage[]; isSending: boolean; onSend: (query: string) => void;
  allowExternal: boolean; onToggleExternal: () => void;
  thinkingMode: boolean; onToggleThinking: () => void;
  models: string[]; selectedModel: string; onSelectModel: (m: string) => void;
  status: StatusFn;
  sidebarMode?: boolean;
  scopePath?: string;
  browsing?: boolean;
  syncing?: boolean;
  onBrowse?: () => void;
  onSync?: () => void;
  onTop?: boolean;
  hasDesktopPin?: boolean;
  onToggleOnTop?: () => void;
  onOpenFull?: () => void;
}

function SourcesDrawer({ sources, externalSources, onOpenDocument }: {
  sources?: SourceRef[]; externalSources?: ExternalSource[]; onOpenDocument: (path: string, page?: number) => void;
}) {
  const local = sources || [];
  const web = externalSources || [];
  const count = local.length + web.length;
  if (!count) return null;

  return (
    <details className="sources">
      <summary>Sources ({count})</summary>
      <div className="sources-body">
        {local.length > 0 && <div className="muted sources-group-label">Sources</div>}
        {local.map((s, i) => {
          const hasPage = typeof s.page === 'number' && s.page > 0;
          const label = <><b>[{i + 1}]</b> {s.title || s.path || 'source'}{hasPage ? ` · p. ${s.page}` : ''}{(s.section_title_clean || s.section_heading) ? ` · ${s.section_title_clean || s.section_heading}` : ''}{typeof s.score === 'number' ? ` · ${s.score.toFixed(3)}` : ''}</>;
          return s.path
            ? <button key={`${s.path}-${i}`} type="button" className="src src-link" title="Open in viewer" onClick={() => onOpenDocument(s.path!, hasPage ? s.page : undefined)}>{label}</button>
            : <span key={i} className="src">{label}</span>;
        })}
        {web.length > 0 && <div className="muted sources-group-label web">Web sources</div>}
        {web.map((s, i) => {
          const title = s.title || s.url || 'web result';
          const isHttp = typeof s.url === 'string' && /^https?:\/\//i.test(s.url);
          return (
            <div key={`${s.url || title}-${i}`} className="src web">
              {isHttp ? <a href={s.url} target="_blank" rel="noopener noreferrer">{title}</a> : <span>{title}</span>}
              {s.snippet && <div className="muted">{s.snippet.slice(0, 160)}</div>}
            </div>
          );
        })}
      </div>
    </details>
  );
}

function AssistantMessage({ msg, onOpenDocument, status }: { msg: ChatMessage; onOpenDocument: (p: string, page?: number) => void; status: StatusFn }) {
  const [copied, setCopied] = useState(false);
  const timer = useRef<number | null>(null);

  if (msg.thinking) {
    return <div className="msg bot"><div className="content thinking"><span className="thinking-dot" aria-hidden="true" /><span>{msg.content}</span></div></div>;
  }

  const onCopy = async () => {
    if (!(await copyTextToClipboard(msg.content))) { status('Could not copy response', true); return; }
    if (timer.current) window.clearTimeout(timer.current);
    setCopied(true);
    timer.current = window.setTimeout(() => setCopied(false), 1600);
  };

  return (
    <div className="msg bot">
      <div className="content">
        <MarkdownView content={msg.content} sources={msg.sources} onOpenSource={onOpenDocument} />
        <SourcesDrawer sources={msg.sources} externalSources={msg.external_sources} onOpenDocument={onOpenDocument} />
      </div>
      <div className={`msg-actions${copied ? ' is-copied' : ''}`}>
        <button type="button" className={`msg-copy-btn${copied ? ' copied' : ''}`} title={copied ? 'Copied' : 'Copy response'} aria-label={copied ? 'Copied' : 'Copy response'} onClick={onCopy}>
          {copied ? <Check size={15} /> : <Copy size={15} />}
        </button>
      </div>
    </div>
  );
}

export function ChatPane(p: Props) {
  const [input, setInput] = useState('');
  const taRef = useRef<HTMLTextAreaElement | null>(null);
  const msgRef = useRef<HTMLDivElement | null>(null);
  const prevCount = useRef(0);

  useEffect(() => {
    const el = taRef.current;
    if (el) { el.style.height = 'auto'; el.style.height = `${Math.min(el.scrollHeight, 200)}px`; }
  }, [input]);

  useEffect(() => {
    const box = msgRef.current;
    if (!box) return;
    const added = p.messages.length !== prevCount.current;
    prevCount.current = p.messages.length;
    if (added || box.scrollHeight - box.scrollTop - box.clientHeight < 100) box.scrollTop = box.scrollHeight;
  }, [p.messages]);

  const submit = () => {
    const q = input.trim();
    if (!q || p.isSending) return;
    setInput('');
    p.onSend(q);
    taRef.current?.focus();
  };

  const workingSetRow = p.workingSet.length > 0 && (
    <div className="workingset">
      {p.workingSet.map((path) => (
        <span key={path} className="chip" title={path}>
          <button type="button" className="chip-label chip-open" title={`View ${path}`} onClick={() => p.onOpenDocument(path)}>{baseName(path)}</button>
          <button type="button" className="chip-x" aria-label="Unpin" onClick={() => p.onUnpinDoc(path)}><X size={12} /></button>
        </span>
      ))}
    </div>
  );

  return (
    <main className="chat">
      {p.sidebarMode ? (
        <header className="chat-head sidebar-head">
          <div className="sidebar-head-row">
            <div className="sidebar-head-left">
              <button type="button" className="head-icon-btn" aria-label="Toggle menu" title="Toggle menu (Ctrl+B)" onClick={p.onToggleSidebar}>
                <PanelLeft size={16} />
              </button>
              <button
                type="button"
                className={`folder-pill${p.browsing || p.syncing ? ' is-busy' : ''}`}
                title={p.scopePath || 'Select a folder'}
                disabled={p.browsing}
                onClick={p.onBrowse}
              >
                <FolderOpen size={14} className="chip-icon" />
                <span className="folder-pill-label">{p.scopePath ? baseName(p.scopePath) : 'Select folder'}</span>
              </button>
            </div>
            <div className="sidebar-head-actions">
              <button type="button" className="head-icon-btn" disabled={p.syncing} aria-label="Resync folder index" title="Resync folder index" onClick={p.onSync}>
                <RefreshCw size={15} className={p.syncing ? 'spin' : ''} />
              </button>
              <button type="button" className="head-icon-btn" aria-label="New chat" title="New chat" onClick={p.onNewChat}>
                <SquarePen size={15} />
              </button>
              {p.hasDesktopPin && (
                <button
                  type="button"
                  className={`head-icon-btn${p.onTop ? ' is-active' : ''}`}
                  aria-label="Toggle always on top"
                  aria-pressed={Boolean(p.onTop)}
                  title={p.onTop ? 'Disable always on top' : 'Keep window on top'}
                  onClick={p.onToggleOnTop}
                >
                  {p.onTop ? <Pin size={15} /> : <PinOff size={15} />}
                </button>
              )}
              <button type="button" className="head-icon-btn" aria-label="Open full window" title="Open full window" onClick={p.onOpenFull}>
                <Maximize2 size={15} />
              </button>
            </div>
          </div>
          {workingSetRow}
        </header>
      ) : (
        <header className="chat-head">
          <div className="head-left">
            <div className="head-title-row">
              <button type="button" className={`sidebar-toggle-btn${p.sidebarCollapsed ? '' : ' desktop-hidden'}`} aria-label="Toggle sidebar" aria-expanded={!p.sidebarCollapsed} title="Toggle sidebar (Ctrl+B)" onClick={p.onToggleSidebar}>
                <PanelLeft size={17} />
              </button>
              <img src="/static/assets/logo.svg" alt="" className={`brand-logo collapsed-brand-logo${p.sidebarCollapsed ? '' : ' desktop-hidden'}`} />
              <div className="title">Ask <span className="muted">· multi-turn RAG over your folder</span></div>
            </div>
            {workingSetRow}
          </div>
          <div className="head-actions">
            <button type="button" className="ghost head-btn" title="Write & export a structured document" onClick={p.onOpenWriteDoc}><FileText size={14} /><span>Write Doc</span></button>
            <button type="button" className="ghost head-btn" title="Generate & download PowerPoint slides" onClick={p.onOpenSlides}><Presentation size={14} /><span>Create Slides</span></button>
            <button type="button" className="ghost head-btn" title="Start a new conversation" onClick={p.onNewChat}><SquarePen size={14} /><span>New chat</span></button>
          </div>
        </header>
      )}

      <div ref={msgRef} className="messages">
        <div className="inner">
          {p.messages.length ? p.messages.map((m) =>
            m.role === 'user'
              ? <div key={m.id} className="msg user"><div className="bubble">{m.content}</div></div>
              : <AssistantMessage key={m.id} msg={m} onOpenDocument={p.onOpenDocument} status={p.status} />,
          ) : (
            <div className="empty">
              <img src="/static/assets/logo.svg" alt="" className="empty-logo" />
              <h2>Ask your documents</h2>
              <p>Pick a folder on the left, update the index, then ask anything.</p>
            </div>
          )}
        </div>
      </div>

      <form className="composer" onSubmit={(e) => { e.preventDefault(); submit(); }}>
        <div className="composer-shell">
          <textarea
            ref={taRef} rows={1} value={input} placeholder="Ask anything about your documents…"
            onChange={(e) => setInput(e.target.value)}
            onKeyDown={(e) => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); submit(); } }}
          />
          <div className="composer-bar">
            <div className="mode-bar" role="group" aria-label="Answer options">
              <button type="button" className="mode-chip" aria-pressed={p.allowExternal} title="Search the web when your folder is not enough" onClick={p.onToggleExternal}>
                <Globe size={15} className="chip-icon" /><span>Web search</span>
              </button>
              <button type="button" className="mode-chip" aria-pressed={p.thinkingMode} title="Reason before answering — slower, more thorough" onClick={p.onToggleThinking}>
                <Sparkles size={15} className="chip-icon" /><span>Think</span>
              </button>
              <select className="mode-select" aria-label="Answering model" value={p.selectedModel} onChange={(e) => p.onSelectModel(e.target.value)}>
                <option value="">{p.models.length ? `Auto (${formatModelLabel(p.models[0])})` : 'Auto'}</option>
                {p.models.map((id) => <option key={id} value={id} title={id}>{formatModelLabel(id)}</option>)}
              </select>
            </div>
            <button type="submit" className={`send-btn${p.isSending ? ' loading' : ''}`} disabled={p.isSending} aria-label="Send" title="Send message (Enter)">
              {!p.isSending && <ArrowUp size={18} />}
            </button>
          </div>
        </div>
      </form>
    </main>
  );
}
