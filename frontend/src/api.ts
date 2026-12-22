export const KEYS = {
  conv: 'docintel_conversation_id',
  ext: 'docintel_external_search',
  think: 'docintel_thinking',
  model: 'docintel_model',
  srcOpen: 'docintel_sources_open',
  histOpen: 'docintel_history_open',
  sidebarWidth: 'docintel_sidebar_width_px',
  sidebarCollapsed: 'docintel_sidebar_collapsed',
  viewerWidth: 'docintel_viewer_width',
} as const;

export interface DesktopBridge {
  toggle_on_top?: () => Promise<boolean>;
  get_state?: () => Promise<{ on_top: boolean }>;
  open_full?: () => Promise<void>;
}

declare global {
  interface Window {
    pywebview?: { api?: DesktopBridge };
  }
}

export const isSidebarModeQuery = (): boolean => {
  try {
    return new URLSearchParams(window.location.search).get('mode') === 'sidebar';
  } catch {
    return false;
  }
};

export const getDesktopBridge = (): DesktopBridge | null => {
  const bridge = window.pywebview?.api;
  return bridge && typeof bridge === 'object' ? bridge : null;
};

export const errMsg = (e: unknown, fallback = 'Request failed'): string =>
  e instanceof Error && e.message ? e.message : fallback;

export function pref(key: string): string | null;
export function pref(key: string, val: string | null): void;
export function pref(key: string, val?: string | null): string | null | void {
  try {
    if (val === undefined) return localStorage.getItem(key);
    val === null || val === '' ? localStorage.removeItem(key) : localStorage.setItem(key, val);
  } catch {
    return val === undefined ? null : undefined;
  }
}

export const baseName = (p?: string | null): string =>
  String(p || '').split(/[/\\]/).filter(Boolean).pop() || String(p || '');

export const formatModelLabel = (ref?: string | null): string => {
  const raw = String(ref || '').trim();
  const idx = raw.indexOf(':');
  return idx >= 0 ? `${raw.slice(idx + 1)} (${raw.slice(0, idx)})` : raw;
};

export const formatChatTime = (ts?: number): string => {
  if (!ts) return '';
  const d = Math.max(0, Math.floor(Date.now() / 1000 - ts));
  if (d < 60) return 'just now';
  if (d < 3600) return `${Math.floor(d / 60)}m ago`;
  return d < 86400 ? `${Math.floor(d / 3600)}h ago` : `${Math.floor(d / 86400)}d ago`;
};

export const formatRelative = (ts?: number): string => {
  if (!ts) return 'never used';
  const days = Math.floor((Date.now() / 1000 - ts) / 86400);
  if (days <= 0) return 'used today';
  if (days === 1) return 'used yesterday';
  return days < 30 ? `used ${days} days ago` : `used ${Math.floor(days / 30)} months ago`;
};

async function parseError(res: Response): Promise<string> {
  const raw = await res.text();
  try {
    const data = raw ? (JSON.parse(raw) as { detail?: string }) : null;
    if (data?.detail) return data.detail;
  } catch { /* plain text */ }
  return res.statusText || `HTTP ${res.status}`;
}

export async function api<T = unknown>(
  url: string,
  opts: { method?: string; body?: unknown; signal?: AbortSignal } = {},
): Promise<T> {
  const headers: Record<string, string> = {};
  const init: RequestInit = { method: opts.method || 'GET', headers, signal: opts.signal };
  if (opts.body !== undefined) {
    headers['Content-Type'] = 'application/json';
    init.body = JSON.stringify(opts.body);
  }
  const res = await fetch(url, init);
  if (!res.ok) throw new Error(await parseError(res));
  const raw = await res.text();
  try { return (raw ? JSON.parse(raw) : null) as T; } catch { return raw as T; }
}

export async function downloadFile(url: string, body: unknown, fallbackName: string): Promise<void> {
  const res = await fetch(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!res.ok) throw new Error(await parseError(res));
  const blobUrl = URL.createObjectURL(await res.blob());
  const match = (res.headers.get('Content-Disposition') || '').match(/filename="?([^";]+)"?/i);
  const a = Object.assign(document.createElement('a'), { href: blobUrl, download: match?.[1] || fallbackName });
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(blobUrl), 1000);
}

export async function streamAsk(
  body: Record<string, unknown>,
  onEvent: (event: string, data: Record<string, unknown>) => void,
  signal?: AbortSignal,
): Promise<void> {
  const res = await fetch('/api/ask/stream', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', Accept: 'text/event-stream' },
    body: JSON.stringify(body),
    signal,
  });
  if (!res.ok) throw new Error(await parseError(res));
  const reader = res.body?.getReader();
  if (!reader) throw new Error('Streaming is not supported by this browser');
  const decoder = new TextDecoder();
  let buf = '';
  const flush = (block: string) => {
    let event = 'message';
    const data: string[] = [];
    for (const line of block.split('\n')) {
      if (line.startsWith('event:')) event = line.slice(6).trim();
      else if (line.startsWith('data:')) data.push(line.slice(5).replace(/^ /, ''));
    }
    if (!data.length) return;
    try { onEvent(event, JSON.parse(data.join('\n')) as Record<string, unknown>); } catch { /* ignore */ }
  };
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buf += decoder.decode(value, { stream: true });
    for (let idx = buf.indexOf('\n\n'); idx >= 0; idx = buf.indexOf('\n\n')) {
      flush(buf.slice(0, idx));
      buf = buf.slice(idx + 2);
    }
  }
  buf += decoder.decode();
  if (buf.trim()) flush(buf);
}

export async function copyTextToClipboard(text: string): Promise<boolean> {
  if (navigator.clipboard?.writeText) {
    try { await navigator.clipboard.writeText(text); return true; } catch { /* fallback */ }
  }
  const ta = Object.assign(document.createElement('textarea'), { value: text });
  ta.setAttribute('readonly', '');
  ta.style.cssText = 'position:fixed;top:-9999px;opacity:0';
  document.body.appendChild(ta);
  ta.select();
  try { return document.execCommand('copy'); } finally { ta.remove(); }
}
