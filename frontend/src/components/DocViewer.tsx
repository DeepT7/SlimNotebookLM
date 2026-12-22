import { useCallback, useEffect, useRef, useState } from 'react';
import { ChevronLeft, ChevronRight, ExternalLink, Minus, Plus, X } from 'lucide-react';
import { api, baseName, errMsg } from '../api';
import type { StatusFn } from '../types';
import { MarkdownView } from './MarkdownView';

const PDFJS_CDN = 'https://cdn.jsdelivr.net/npm/pdfjs-dist@4.10.38/build';
const clamp = (v: number, lo: number, hi: number) => Math.max(lo, Math.min(hi, v));
const rawUrl = (p: string) => '/api/file/raw?path=' + encodeURIComponent(p);

interface PdfPageObj {
  getViewport: (o: { scale: number }) => { width: number; height: number };
  render: (o: { canvasContext: CanvasRenderingContext2D; viewport: { width: number; height: number } }) => { promise: Promise<void>; cancel: () => void };
}
interface PdfDocObj { numPages: number; getPage: (n: number) => Promise<PdfPageObj>; destroy: () => void; }
interface PdfJsLib { GlobalWorkerOptions: { workerSrc: string }; getDocument: (url: string) => { promise: Promise<PdfDocObj> }; }
interface PageState {
  wrapper: HTMLDivElement; canvas: HTMLCanvasElement;
  baseWidth: number; baseHeight: number; scale: number;
  rendered: boolean; renderTask: { cancel: () => void } | null;
}
interface PreviewPayload {
  kind: string; path?: string; pdf_url?: string; name?: string; text?: string;
  from_index?: boolean; libreoffice_missing?: boolean; truncated?: boolean;
}

let pdfjsPromise: Promise<PdfJsLib> | null = null;
function loadPdfJs(): Promise<PdfJsLib> {
  if (!pdfjsPromise) {
    pdfjsPromise = (async () => {
      try {
        const localUrl = '/static/vendor/pdfjs/pdf.min.mjs';
        const mod = (await import(/* @vite-ignore */ localUrl)) as PdfJsLib;
        mod.GlobalWorkerOptions.workerSrc = '/static/vendor/pdfjs/pdf.worker.min.mjs';
        return mod;
      } catch {
        const mod = (await import(/* @vite-ignore */ `${PDFJS_CDN}/pdf.min.mjs`)) as PdfJsLib;
        mod.GlobalWorkerOptions.workerSrc = URL.createObjectURL(new Blob([`import "${PDFJS_CDN}/pdf.worker.min.mjs";`], { type: 'text/javascript' }));
        return mod;
      }
    })().catch((err) => { pdfjsPromise = null; throw err; });
  }
  return pdfjsPromise;
}

interface Props {
  path: string; pageRequest: { page?: number; seq: number } | null;
  width: number; onClose: () => void; status: StatusFn;
}

export function DocViewer({ path, pageRequest, width, onClose, status }: Props) {
  const [viewerState, setViewerState] = useState<{ msg: string; err: boolean } | null>(null);
  const [mode, setMode] = useState<'none' | 'pdf' | 'preview'>('none');
  const [preview, setPreview] = useState<PreviewPayload | null>(null);
  const [page, setPage] = useState(1);
  const [pageInput, setPageInput] = useState('1');
  const [totalPages, setTotalPages] = useState(0);
  const [zoom, setZoom] = useState<{ mode: 'fit' | 'manual'; scale: number }>({ mode: 'fit', scale: 1 });

  const bodyRef = useRef<HTMLDivElement | null>(null);
  const pdfRef = useRef<HTMLDivElement | null>(null);
  const docRef = useRef<PdfDocObj | null>(null);
  const statesRef = useRef<Map<number, PageState>>(new Map());
  const visRef = useRef<Map<number, number>>(new Map());
  const obsRef = useRef<IntersectionObserver | null>(null);
  const tokenRef = useRef(0);
  const flashRef = useRef<number | null>(null);
  const loadedPathRef = useRef('');
  const zoomRef = useRef(zoom);
  const pageRef = useRef(page);
  zoomRef.current = zoom;
  pageRef.current = page;

  useEffect(() => setPageInput(totalPages ? String(page) : '0'), [page, totalPages]);

  const cancelTask = (st?: PageState) => {
    try { st?.renderTask?.cancel(); } catch { /* ignore */ }
    if (st) st.renderTask = null;
  };

  const teardown = useCallback(() => {
    obsRef.current?.disconnect(); obsRef.current = null;
    statesRef.current.forEach(cancelTask);
    statesRef.current.clear();
    visRef.current.clear();
    if (flashRef.current) { window.clearTimeout(flashRef.current); flashRef.current = null; }
    try { docRef.current?.destroy(); } catch { /* ignore */ }
    docRef.current = null;
    setTotalPages(0); setPage(1);
    if (pdfRef.current) pdfRef.current.innerHTML = '';
  }, []);

  const calcScale = useCallback((baseW: number) =>
    zoomRef.current.mode === 'manual'
      ? zoomRef.current.scale
      : clamp((bodyRef.current ? Math.max(240, bodyRef.current.clientWidth - 40) : 640) / Math.max(1, baseW), 0.5, 3.0),
  []);

  const renderPage = useCallback(async (n: number, token: number) => {
    const st = statesRef.current.get(n);
    const doc = docRef.current;
    if (!st || !doc || token !== tokenRef.current) return;
    const sc = calcScale(st.baseWidth);
    if (st.rendered && Math.abs(st.scale - sc) < 0.01) return;
    cancelTask(st);
    st.rendered = false; st.scale = sc;
    st.wrapper.style.width = `${Math.round(st.baseWidth * sc)}px`;
    st.wrapper.style.height = `${Math.round(st.baseHeight * sc)}px`;
    try {
      const p = await doc.getPage(n);
      if (token !== tokenRef.current || statesRef.current.get(n) !== st) return;
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      const vp = p.getViewport({ scale: sc });
      const rvp = p.getViewport({ scale: sc * dpr });
      st.canvas.width = Math.max(1, Math.floor(rvp.width));
      st.canvas.height = Math.max(1, Math.floor(rvp.height));
      st.canvas.style.width = `${Math.floor(vp.width)}px`;
      st.canvas.style.height = `${Math.floor(vp.height)}px`;
      const ctx = st.canvas.getContext('2d', { alpha: false });
      if (!ctx) return;
      ctx.fillStyle = '#fff'; ctx.fillRect(0, 0, st.canvas.width, st.canvas.height);
      const task = p.render({ canvasContext: ctx, viewport: rvp });
      st.renderTask = task;
      await task.promise;
      if (token === tokenRef.current && statesRef.current.get(n) === st) { st.renderTask = null; st.rendered = true; }
    } catch (e) {
      if ((e as { name?: string })?.name !== 'RenderingCancelledException') cancelTask(st);
    }
  }, [calcScale]);

  const relayout = useCallback(() => {
    const token = tokenRef.current;
    if (!docRef.current) return;
    statesRef.current.forEach((st, n) => {
      const sc = calcScale(st.baseWidth);
      st.wrapper.style.width = `${Math.round(st.baseWidth * sc)}px`;
      st.wrapper.style.height = `${Math.round(st.baseHeight * sc)}px`;
      if (Math.abs(st.scale - sc) >= 0.01) { cancelTask(st); st.rendered = false; }
      if ((visRef.current.get(n) || 0) > 0 || n === pageRef.current) void renderPage(n, token);
    });
  }, [calcScale, renderPage]);

  const goToPage = useCallback((n: number, opts?: { highlight?: boolean; smooth?: boolean }) => {
    const doc = docRef.current;
    if (!doc) return;
    const t = clamp(Math.floor(Number(n) || 1), 1, doc.numPages);
    setPage(t);
    const st = statesRef.current.get(t);
    if (!st) return;
    st.wrapper.scrollIntoView({ behavior: opts?.smooth === false ? 'auto' : 'smooth', block: 'start' });
    const tok = tokenRef.current;
    void renderPage(t, tok);
    if (t + 1 <= doc.numPages) void renderPage(t + 1, tok);
    if (t - 1 >= 1) void renderPage(t - 1, tok);
    if (opts?.highlight) {
      pdfRef.current?.querySelectorAll('.pdf-page-flash').forEach((el) => el.classList.remove('pdf-page-flash'));
      void st.wrapper.offsetWidth;
      st.wrapper.classList.add('pdf-page-flash');
      if (flashRef.current) window.clearTimeout(flashRef.current);
      flashRef.current = window.setTimeout(() => st.wrapper.classList.remove('pdf-page-flash'), 1800);
    }
  }, [renderPage]);

  const openPdf = useCallback(async (url: string, targetPage: number | undefined, token: number) => {
    setMode('pdf'); setPreview(null);
    if (bodyRef.current) bodyRef.current.scrollTop = 0;
    if (pdfRef.current) pdfRef.current.innerHTML = '';
    setViewerState({ msg: url.includes('as_pdf=1') ? 'Converting to PDF…' : 'Loading PDF…', err: false });
    try {
      const lib = await loadPdfJs();
      if (token !== tokenRef.current) return;
      const doc = await lib.getDocument(url).promise;
      if (token !== tokenRef.current) { try { doc.destroy(); } catch { /* ignore */ } return; }
      docRef.current = doc;
      setTotalPages(doc.numPages);
      setPage(clamp(Math.floor(Number(targetPage) || 1), 1, doc.numPages));
      const p1 = await doc.getPage(1);
      if (token !== tokenRef.current || !pdfRef.current) return;
      const vp = p1.getViewport({ scale: 1 });
      const sc = calcScale(vp.width);
      const frag = document.createDocumentFragment();
      for (let i = 1; i <= doc.numPages; i++) {
        const wrapper = Object.assign(document.createElement('div'), { className: 'pdf-page' });
        wrapper.dataset.page = String(i);
        wrapper.style.width = `${Math.round(vp.width * sc)}px`;
        wrapper.style.height = `${Math.round(vp.height * sc)}px`;
        const canvas = document.createElement('canvas');
        canvas.setAttribute('aria-label', `Page ${i}`);
        const badge = Object.assign(document.createElement('span'), { className: 'pdf-page-num', textContent: String(i) });
        wrapper.append(canvas, badge);
        frag.appendChild(wrapper);
        statesRef.current.set(i, { wrapper, canvas, baseWidth: vp.width, baseHeight: vp.height, scale: 0, rendered: false, renderTask: null });
      }
      pdfRef.current.appendChild(frag);
      setViewerState(null);

      if (bodyRef.current && 'IntersectionObserver' in window) {
        obsRef.current = new IntersectionObserver((entries) => {
          if (token !== tokenRef.current) return;
          for (const e of entries) {
            const n = Number((e.target as HTMLElement).dataset.page);
            if (!n) continue;
            visRef.current.set(n, e.isIntersecting ? e.intersectionRatio : 0);
            if (e.isIntersecting) void renderPage(n, token);
          }
          let best = pageRef.current; let ratio = 0;
          visRef.current.forEach((r, n) => { if (r > ratio || (r === ratio && r > 0 && n < best)) { ratio = r; best = n; } });
          if (ratio > 0 && best !== pageRef.current) setPage(best);
        }, { root: bodyRef.current, rootMargin: '400px 0px', threshold: [0, 0.15, 0.35, 0.6, 0.85, 1] });
        statesRef.current.forEach((st) => obsRef.current!.observe(st.wrapper));
      }

      if (targetPage && targetPage > 1) goToPage(targetPage, { highlight: true, smooth: false });
      else { void renderPage(1, token); if (doc.numPages > 1) void renderPage(2, token); }

      for (let i = 2; i <= Math.min(doc.numPages, 120); i++) {
        doc.getPage(i).then((pg) => {
          const st = statesRef.current.get(i);
          if (token !== tokenRef.current || !st) return;
          const v = pg.getViewport({ scale: 1 });
          if (Math.abs(v.width - st.baseWidth) > 1 || Math.abs(v.height - st.baseHeight) > 1) {
            st.baseWidth = v.width; st.baseHeight = v.height;
            const s = calcScale(v.width);
            st.wrapper.style.width = `${Math.round(v.width * s)}px`;
            st.wrapper.style.height = `${Math.round(v.height * s)}px`;
            if (st.rendered) { st.rendered = false; void renderPage(i, token); }
          }
        }).catch(() => {});
      }
    } catch (e) {
      if (token !== tokenRef.current) return;
      teardown();
      const msg = errMsg(e, 'unknown error');
      setViewerState({ msg: `Could not render PDF: ${msg}`, err: true });
      status(msg, true);
    }
  }, [calcScale, goToPage, renderPage, status, teardown]);

  useEffect(() => {
    if (!path) { tokenRef.current++; loadedPathRef.current = ''; teardown(); setMode('none'); setPreview(null); setViewerState(null); return; }
    const target = pageRequest?.page && pageRequest.page > 0 ? Math.floor(pageRequest.page) : undefined;
    if (loadedPathRef.current === path && docRef.current) { if (target) goToPage(target, { highlight: true }); return; }
    loadedPathRef.current = path;
    const tok = ++tokenRef.current;
    teardown(); setMode('none'); setPreview(null);
    setViewerState({ msg: 'Loading document…', err: false });
    if (path.toLowerCase().endsWith('.pdf')) { void openPdf(rawUrl(path), target, tok); return; }
    api<PreviewPayload>('/api/file/preview?path=' + encodeURIComponent(path)).then((data) => {
      if (tok !== tokenRef.current) return;
      if (data.kind === 'pdf') void openPdf(data.pdf_url || rawUrl(data.path || path), target, tok);
      else { setViewerState(null); setMode('preview'); setPreview(data); if (bodyRef.current) bodyRef.current.scrollTop = 0; }
    }).catch((e) => {
      if (tok !== tokenRef.current) return;
      const msg = errMsg(e, 'unknown error');
      setViewerState({ msg: `Could not open document: ${msg}`, err: true });
      status(msg, true);
    });
  }, [path, pageRequest, goToPage, openPdf, status, teardown]);

  useEffect(() => { if (mode === 'pdf') relayout(); }, [zoom, mode, relayout]);
  useEffect(() => {
    const body = bodyRef.current;
    if (!body || !('ResizeObserver' in window)) return;
    let timer: number | null = null;
    const ro = new ResizeObserver(() => {
      if (!docRef.current || zoomRef.current.mode !== 'fit') return;
      if (timer) window.clearTimeout(timer);
      timer = window.setTimeout(relayout, 120);
    });
    ro.observe(body);
    return () => { if (timer) window.clearTimeout(timer); ro.disconnect(); };
  }, [relayout]);
  useEffect(() => teardown, [teardown]);

  if (!path) return null;
  const stepZoom = (delta: number) => {
    const base = zoom.mode === 'fit' ? statesRef.current.get(page)?.scale || 1 : zoom.scale;
    setZoom({ mode: 'manual', scale: clamp(Math.round((base + delta) * 100) / 100, 0.5, 3.0) });
  };

  return (
    <aside className="doc-viewer" style={{ width: `${width}px` }} aria-label="Document viewer">
      <div className="viewer-head">
        <div className="viewer-title-wrap">
          <div className="viewer-title">{baseName(path)}</div>
          <div className="viewer-subtitle muted" title={path}>{path}</div>
        </div>
        <div className="viewer-head-actions">
          {mode === 'pdf' && (
            <div className="pdf-controls">
              <button type="button" className="ghost small viewer-icon-btn" aria-label="Previous page" disabled={!totalPages || page <= 1} onClick={() => goToPage(page - 1)}><ChevronLeft size={15} /></button>
              <span className="pdf-page-nav">
                <input type="number" min={1} value={pageInput} aria-label="Current page" onChange={(e) => setPageInput(e.target.value)} onKeyDown={(e) => { if (e.key === 'Enter') { e.preventDefault(); goToPage(Number(pageInput)); e.currentTarget.blur(); } }} onBlur={() => goToPage(Number(pageInput))} />
                <span className="muted">/ {totalPages}</span>
              </span>
              <button type="button" className="ghost small viewer-icon-btn" aria-label="Next page" disabled={!totalPages || page >= totalPages} onClick={() => goToPage(page + 1)}><ChevronRight size={15} /></button>
              <span className="pdf-sep" aria-hidden="true" />
              <button type="button" className="ghost small viewer-icon-btn" aria-label="Zoom out" onClick={() => stepZoom(-0.25)}><Minus size={14} /></button>
              <button type="button" className="ghost small pdf-zoom-fit" onClick={() => setZoom({ mode: 'fit', scale: 1 })}>{zoom.mode === 'fit' ? 'Fit' : `${Math.round(zoom.scale * 100)}%`}</button>
              <button type="button" className="ghost small viewer-icon-btn" aria-label="Zoom in" onClick={() => stepZoom(0.25)}><Plus size={14} /></button>
            </div>
          )}
          <a className="ghost small viewer-raw-link" href={rawUrl(path)} target="_blank" rel="noopener noreferrer"><ExternalLink size={13} /><span>Open raw</span></a>
          <button type="button" className="modal-x" aria-label="Close document viewer" onClick={onClose}><X size={16} /></button>
        </div>
      </div>

      <div ref={bodyRef} className="viewer-body">
        {viewerState && <div className={`viewer-state muted${viewerState.err ? ' error' : ''}`}>{viewerState.msg}</div>}
        <div ref={pdfRef} className="pdf-container" hidden={mode !== 'pdf'} />
        {mode === 'preview' && preview && (
          <div className="doc-text-container">
            {preview.kind === 'markdown' ? (
              <>
                {preview.from_index && <div className="viewer-banner">{preview.libreoffice_missing ? 'Preview extracted from the search index. Install LibreOffice (soffice) for full-layout PDF preview, or click "Open raw" to download.' : 'Preview extracted from the search index. Use "Open raw" to download the original file.'}</div>}
                {preview.truncated && <div className="viewer-banner">File preview truncated because it exceeds the size limit.</div>}
                <MarkdownView content={preview.text || ''} className="viewer-md" />
              </>
            ) : preview.kind === 'text' ? (
              <>
                {preview.truncated && <div className="viewer-banner">File preview truncated because it exceeds the size limit.</div>}
                <pre className="code viewer-code"><code>{preview.text || ''}</code></pre>
              </>
            ) : (
              <div className="viewer-unsupported">
                <p>Inline preview is not available for <strong>{preview.name || baseName(path)}</strong>.</p>
                <a className="viewer-download-btn" href={rawUrl(path)} target="_blank" rel="noopener noreferrer">Open / Download file</a>
              </div>
            )}
          </div>
        )}
      </div>
    </aside>
  );
}
