const PDFJS_CDN_BASE = 'https://cdn.jsdelivr.net/npm/pdfjs-dist@4.10.38/build';
const VIEWER_WIDTH_KEY = 'docintel_viewer_width';
const MIN_ZOOM = 0.5;
const MAX_ZOOM = 3.0;
const ZOOM_STEP = 0.25;
const MIN_WIDTH = 320;

let deps = {
  api: null,
  status: () => {},
  renderMarkdown: (s) => s,
  escapeHtml: (s) => String(s),
  onActivePathChange: () => {},
};

let pdfjsPromise = null;
let pdfDoc = null;
let activePath = '';
let loadToken = 0;
let currentPage = 1;
let totalPages = 0;
let zoomMode = 'fit'; // 'fit' | 'manual'
let manualScale = 1.0;
let pageObserver = null;
let resizeObserver = null;
let resizeTimer = null;
let pageStates = new Map(); // pageNum -> { wrapper, canvas, baseWidth, baseHeight, scale, rendered, rendering, renderTask }
let visibilityRatios = new Map(); // pageNum -> ratio
let flashTimer = null;

const el = (id) => document.getElementById(id);

function baseName(p) {
  return String(p || '').split('/').filter(Boolean).pop() || p;
}

function rawUrl(path) {
  return '/api/file/raw?path=' + encodeURIComponent(path);
}

function clamp(val, min, max) {
  return Math.max(min, Math.min(max, val));
}

function readStoredWidth() {
  try {
    return localStorage.getItem(VIEWER_WIDTH_KEY) || '';
  } catch {
    return '';
  }
}

function saveStoredWidth(val) {
  try {
    if (val) localStorage.setItem(VIEWER_WIDTH_KEY, val);
  } catch {}
}

async function loadPdfJs() {
  if (pdfjsPromise) return pdfjsPromise;
  pdfjsPromise = (async () => {
    try {
      const mod = await import('./vendor/pdfjs/pdf.min.mjs');
      mod.GlobalWorkerOptions.workerSrc = '/static/vendor/pdfjs/pdf.worker.min.mjs';
      return mod;
    } catch (localErr) {
      console.warn('Local PDF.js load failed, falling back to CDN:', localErr);
      const mod = await import(`${PDFJS_CDN_BASE}/pdf.min.mjs`);
      const workerBlob = new Blob(
        [`import "${PDFJS_CDN_BASE}/pdf.worker.min.mjs";`],
        { type: 'text/javascript' },
      );
      mod.GlobalWorkerOptions.workerSrc = URL.createObjectURL(workerBlob);
      return mod;
    }
  })().catch((err) => {
    pdfjsPromise = null;
    throw err;
  });
  return pdfjsPromise;
}

function setViewerState(message, isError = false) {
  const box = el('viewerState');
  if (!box) return;
  if (!message) {
    box.hidden = true;
    box.textContent = '';
    box.classList.remove('error');
    return;
  }
  box.hidden = false;
  box.textContent = message;
  box.classList.toggle('error', isError);
}

function cancelPageRender(state) {
  if (state?.renderTask) {
    try { state.renderTask.cancel(); } catch {}
    state.renderTask = null;
  }
  if (state) state.rendering = false;
}

function teardownPdf() {
  if (pageObserver) {
    pageObserver.disconnect();
    pageObserver = null;
  }
  for (const state of pageStates.values()) cancelPageRender(state);
  pageStates.clear();
  visibilityRatios.clear();
  if (flashTimer) {
    clearTimeout(flashTimer);
    flashTimer = null;
  }
  if (pdfDoc) {
    const doc = pdfDoc;
    pdfDoc = null;
    try { doc.destroy(); } catch {}
  }
  totalPages = 0;
  currentPage = 1;
  const pdfContainer = el('pdfContainer');
  if (pdfContainer) pdfContainer.innerHTML = '';
}

function updatePdfControls() {
  const pageInput = el('pdfPageInput');
  const pageCount = el('pdfPageCount');
  const btnPrev = el('btnPdfPrev');
  const btnNext = el('btnPdfNext');
  const btnZoomFit = el('btnPdfZoomFit');

  if (pageInput) pageInput.value = totalPages ? String(currentPage) : '0';
  if (pageCount) pageCount.textContent = String(totalPages || 0);
  if (btnPrev) btnPrev.disabled = !totalPages || currentPage <= 1;
  if (btnNext) btnNext.disabled = !totalPages || currentPage >= totalPages;
  if (btnZoomFit) {
    if (zoomMode === 'fit') {
      btnZoomFit.textContent = 'Fit';
      btnZoomFit.title = 'Fit to width (currently auto-fit)';
    } else {
      btnZoomFit.textContent = `${Math.round(manualScale * 100)}%`;
      btnZoomFit.title = 'Click to reset to fit width';
    }
  }
}

function computePageScale(baseWidth) {
  if (zoomMode === 'manual') return manualScale;
  const body = el('viewerBody');
  const available = body ? Math.max(240, body.clientWidth - 40) : 640;
  return clamp(available / Math.max(1, baseWidth), MIN_ZOOM, MAX_ZOOM);
}

async function renderPageCanvas(pageNum, token) {
  const state = pageStates.get(pageNum);
  if (!state || !pdfDoc || token !== loadToken) return;
  const targetScale = computePageScale(state.baseWidth);
  if (state.rendered && Math.abs(state.scale - targetScale) < 0.01) return;

  cancelPageRender(state);
  state.rendering = true;
  state.rendered = false;
  state.scale = targetScale;

  const dpr = Math.min(window.devicePixelRatio || 1, 2);
  const cssWidth = Math.round(state.baseWidth * targetScale);
  const cssHeight = Math.round(state.baseHeight * targetScale);
  state.wrapper.style.width = `${cssWidth}px`;
  state.wrapper.style.height = `${cssHeight}px`;

  try {
    const page = await pdfDoc.getPage(pageNum);
    if (token !== loadToken || !pdfDoc || pageStates.get(pageNum) !== state) return;

    const viewport = page.getViewport({ scale: targetScale });
    const renderViewport = page.getViewport({ scale: targetScale * dpr });
    const canvas = state.canvas;
    canvas.width = Math.max(1, Math.floor(renderViewport.width));
    canvas.height = Math.max(1, Math.floor(renderViewport.height));
    canvas.style.width = `${Math.floor(viewport.width)}px`;
    canvas.style.height = `${Math.floor(viewport.height)}px`;

    const ctx = canvas.getContext('2d', { alpha: false });
    if (!ctx) return;
    ctx.fillStyle = '#ffffff';
    ctx.fillRect(0, 0, canvas.width, canvas.height);

    const task = page.render({ canvasContext: ctx, viewport: renderViewport });
    state.renderTask = task;
    await task.promise;
    if (token === loadToken && pageStates.get(pageNum) === state) {
      state.renderTask = null;
      state.rendering = false;
      state.rendered = true;
      state.wrapper.classList.add('rendered');
    }
  } catch (err) {
    if (err?.name === 'RenderingCancelledException') return;
    if (token === loadToken) {
      console.error(`Failed to render PDF page ${pageNum}:`, err);
    }
    if (pageStates.get(pageNum) === state) {
      state.renderTask = null;
      state.rendering = false;
    }
  }
}

function updateCurrentPageFromVisibility() {
  let bestPage = currentPage;
  let bestRatio = 0;
  for (const [pageNum, ratio] of visibilityRatios.entries()) {
    if (ratio > bestRatio || (ratio === bestRatio && ratio > 0 && pageNum < bestPage)) {
      bestRatio = ratio;
      bestPage = pageNum;
    }
  }
  if (bestRatio > 0 && bestPage !== currentPage) {
    currentPage = bestPage;
    updatePdfControls();
  }
}

function setupPageObserver(token) {
  if (pageObserver) pageObserver.disconnect();
  const root = el('viewerBody');
  if (!root || !('IntersectionObserver' in window)) return;

  pageObserver = new IntersectionObserver(
    (entries) => {
      if (token !== loadToken) return;
      for (const entry of entries) {
        const pageNum = Number(entry.target.dataset.page);
        if (!pageNum) continue;
        visibilityRatios.set(pageNum, entry.isIntersecting ? entry.intersectionRatio : 0);
        if (entry.isIntersecting) {
          renderPageCanvas(pageNum, token);
        }
      }
      updateCurrentPageFromVisibility();
    },
    {
      root,
      rootMargin: '400px 0px',
      threshold: [0, 0.15, 0.35, 0.6, 0.85, 1],
    },
  );

  for (const state of pageStates.values()) {
    pageObserver.observe(state.wrapper);
  }
}

function relayoutPdfPages(token = loadToken) {
  if (!pdfDoc || token !== loadToken) return;
  for (const [pageNum, state] of pageStates.entries()) {
    const scale = computePageScale(state.baseWidth);
    state.wrapper.style.width = `${Math.round(state.baseWidth * scale)}px`;
    state.wrapper.style.height = `${Math.round(state.baseHeight * scale)}px`;
    if (Math.abs(state.scale - scale) >= 0.01) {
      cancelPageRender(state);
      state.rendered = false;
      state.wrapper.classList.remove('rendered');
    }
    const ratio = visibilityRatios.get(pageNum) || 0;
    if (ratio > 0 || pageNum === currentPage) {
      renderPageCanvas(pageNum, token);
    }
  }
  updatePdfControls();
}

function goToPage(pageNum, { highlight = false, smooth = true } = {}) {
  if (!pdfDoc || !totalPages) return;
  const target = clamp(Math.floor(Number(pageNum) || 1), 1, totalPages);
  currentPage = target;
  updatePdfControls();

  const state = pageStates.get(target);
  if (!state) return;
  state.wrapper.scrollIntoView({ behavior: smooth ? 'smooth' : 'auto', block: 'start' });
  renderPageCanvas(target, loadToken);
  if (target + 1 <= totalPages) renderPageCanvas(target + 1, loadToken);
  if (target - 1 >= 1) renderPageCanvas(target - 1, loadToken);

  if (highlight) {
    document.querySelectorAll('.pdf-page.pdf-page-flash').forEach((n) => n.classList.remove('pdf-page-flash'));
    void state.wrapper.offsetWidth;
    state.wrapper.classList.add('pdf-page-flash');
    if (flashTimer) clearTimeout(flashTimer);
    flashTimer = setTimeout(() => state.wrapper.classList.remove('pdf-page-flash'), 1800);
  }
}

async function openPdf(path, targetPage, token, pdfUrl = rawUrl(path)) {
  const pdfControls = el('pdfControls');
  const pdfContainer = el('pdfContainer');
  const textContainer = el('docTextContainer');
  const body = el('viewerBody');

  if (pdfControls) pdfControls.hidden = false;
  if (textContainer) { textContainer.hidden = true; textContainer.innerHTML = ''; }
  if (pdfContainer) { pdfContainer.hidden = false; pdfContainer.innerHTML = ''; }
  if (body) body.scrollTop = 0;

  setViewerState(pdfUrl.includes('as_pdf=1') ? 'Converting to PDF…' : 'Loading PDF…');
  try {
    const pdfjsLib = await loadPdfJs();
    if (token !== loadToken) return;

    const loadingTask = pdfjsLib.getDocument(pdfUrl);
    const doc = await loadingTask.promise;
    if (token !== loadToken) {
      try { doc.destroy(); } catch {}
      return;
    }

    pdfDoc = doc;
    totalPages = doc.numPages;
    currentPage = clamp(Math.floor(Number(targetPage) || 1), 1, totalPages);
    updatePdfControls();

    const firstPage = await doc.getPage(1);
    if (token !== loadToken) return;
    const defaultVp = firstPage.getViewport({ scale: 1 });
    const defaultScale = computePageScale(defaultVp.width);

    const frag = document.createDocumentFragment();
    for (let i = 1; i <= totalPages; i++) {
      const wrapper = document.createElement('div');
      wrapper.className = 'pdf-page';
      wrapper.dataset.page = String(i);
      wrapper.style.width = `${Math.round(defaultVp.width * defaultScale)}px`;
      wrapper.style.height = `${Math.round(defaultVp.height * defaultScale)}px`;

      const canvas = document.createElement('canvas');
      canvas.setAttribute('aria-label', `Page ${i}`);
      wrapper.appendChild(canvas);

      const badge = document.createElement('span');
      badge.className = 'pdf-page-num';
      badge.textContent = String(i);
      wrapper.appendChild(badge);

      frag.appendChild(wrapper);
      pageStates.set(i, {
        wrapper,
        canvas,
        baseWidth: defaultVp.width,
        baseHeight: defaultVp.height,
        scale: 0,
        rendered: false,
        rendering: false,
        renderTask: null,
      });
    }
    pdfContainer.appendChild(frag);
    setViewerState('');

    // Refresh exact dimensions per page lazily for mixed-orientation PDFs.
    doc.getPage(1).then(() => {
      if (token !== loadToken) return;
      setupPageObserver(token);
      if (targetPage && targetPage > 1) {
        goToPage(targetPage, { highlight: true, smooth: false });
      } else {
        renderPageCanvas(1, token);
        if (totalPages > 1) renderPageCanvas(2, token);
      }
    });

    // Refine dimensions for pages beyond page 1 in the background (best-effort).
    for (let i = 2; i <= Math.min(totalPages, 120); i++) {
      doc.getPage(i).then((p) => {
        if (token !== loadToken) return;
        const state = pageStates.get(i);
        if (!state) return;
        const vp = p.getViewport({ scale: 1 });
        if (Math.abs(vp.width - state.baseWidth) > 1 || Math.abs(vp.height - state.baseHeight) > 1) {
          state.baseWidth = vp.width;
          state.baseHeight = vp.height;
          const sc = computePageScale(vp.width);
          state.wrapper.style.width = `${Math.round(vp.width * sc)}px`;
          state.wrapper.style.height = `${Math.round(vp.height * sc)}px`;
          if (state.rendered) {
            state.rendered = false;
            renderPageCanvas(i, token);
          }
        }
      }).catch(() => {});
    }
  } catch (err) {
    if (token !== loadToken) return;
    teardownPdf();
    setViewerState(`Could not render PDF: ${err?.message || 'unknown error'}`, true);
    deps.status?.(err?.message || 'Could not load PDF', true);
  }
}

async function openTextPreview(path, data, token) {
  if (token !== loadToken) return;
  const pdfControls = el('pdfControls');
  const pdfContainer = el('pdfContainer');
  const textContainer = el('docTextContainer');
  const body = el('viewerBody');

  if (pdfControls) pdfControls.hidden = true;
  if (pdfContainer) pdfContainer.hidden = true;
  if (textContainer) textContainer.hidden = false;
  if (body) body.scrollTop = 0;

  setViewerState('');
  const esc = deps.escapeHtml;

  if (data.kind === 'markdown') {
    const noteText = data.from_index
      ? (data.libreoffice_missing
          ? 'Preview extracted from the search index. Install LibreOffice (soffice) for full-layout PDF preview, or click "Open raw" to download.'
          : 'Preview extracted from the search index. Use "Open raw" to download the original file.')
      : '';
    const note = noteText ? `<div class="viewer-banner">${noteText}</div>` : '';
    const trunc = data.truncated
      ? '<div class="viewer-banner">File preview truncated because it exceeds the size limit.</div>'
      : '';
    textContainer.innerHTML = `${note}${trunc}<div class="md viewer-md">${deps.renderMarkdown(data.text || '')}</div>`;
  } else if (data.kind === 'text') {
    const trunc = data.truncated
      ? '<div class="viewer-banner">File preview truncated because it exceeds the size limit.</div>'
      : '';
    textContainer.innerHTML = `${trunc}<pre class="code viewer-code"><code>${esc(data.text || '')}</code></pre>`;
  } else {
    textContainer.innerHTML =
      `<div class="viewer-unsupported">` +
      `<p>Inline preview is not available for <strong>${esc(data.name || baseName(path))}</strong>.</p>` +
      `<a class="viewer-download-btn" href="${esc(rawUrl(path))}" target="_blank" rel="noopener">Open / Download file</a>` +
      `</div>`;
  }
}

function setPanelVisible(open) {
  const app = document.querySelector('.app');
  const viewer = el('docViewer');
  const resizer = el('viewerResizer');
  if (viewer) viewer.hidden = !open;
  if (resizer) resizer.hidden = !open;
  if (app) {
    app.classList.toggle('viewer-open', open);
    if (open) {
      const saved = readStoredWidth();
      if (saved) app.style.setProperty('--viewer-width', saved);
    }
  }
}

export function getActiveViewerPath() {
  return activePath;
}

export function closeViewer() {
  loadToken++;
  teardownPdf();
  activePath = '';
  const textContainer = el('docTextContainer');
  if (textContainer) textContainer.innerHTML = '';
  setViewerState('');
  setPanelVisible(false);
  deps.onActivePathChange?.('');
}

export async function openDocument(path, { page } = {}) {
  const cleanPath = String(path || '').trim();
  if (!cleanPath) return;

  const targetPage = Number(page) > 0 ? Math.floor(Number(page)) : undefined;
  const isSamePdf = activePath === cleanPath && pdfDoc !== null;

  setPanelVisible(true);
  if (isSamePdf) {
    if (targetPage) goToPage(targetPage, { highlight: true });
    return;
  }

  const token = ++loadToken;
  teardownPdf();
  activePath = cleanPath;
  deps.onActivePathChange?.(activePath);

  const title = el('viewerTitle');
  const subtitle = el('viewerSubtitle');
  const rawLink = el('btnViewerRaw');
  if (title) title.textContent = baseName(cleanPath);
  if (subtitle) {
    subtitle.textContent = cleanPath;
    subtitle.title = cleanPath;
  }
  if (rawLink) rawLink.href = rawUrl(cleanPath);

  const pdfControls = el('pdfControls');
  const pdfContainer = el('pdfContainer');
  const textContainer = el('docTextContainer');
  if (pdfControls) pdfControls.hidden = true;
  if (pdfContainer) pdfContainer.hidden = true;
  if (textContainer) { textContainer.hidden = true; textContainer.innerHTML = ''; }
  setViewerState('Loading document…');

  if (cleanPath.toLowerCase().endsWith('.pdf')) {
    await openPdf(cleanPath, targetPage, token, rawUrl(cleanPath));
    return;
  }

  try {
    const data = await deps.api('/api/file/preview?path=' + encodeURIComponent(cleanPath));
    if (token !== loadToken) return;
    if (data.kind === 'pdf') {
      await openPdf(data.path || cleanPath, targetPage, token, data.pdf_url || rawUrl(cleanPath));
    } else {
      await openTextPreview(cleanPath, data, token);
    }
  } catch (err) {
    if (token !== loadToken) return;
    setViewerState(`Could not open document: ${err?.message || 'unknown error'}`, true);
    deps.status?.(err?.message || 'Could not open document', true);
  }
}

function bindResizer() {
  const resizer = el('viewerResizer');
  const app = document.querySelector('.app');
  if (!resizer || !app) return;

  let dragging = false;
  resizer.addEventListener('pointerdown', (e) => {
    dragging = true;
    resizer.classList.add('dragging');
    resizer.setPointerCapture?.(e.pointerId);
    document.body.style.userSelect = 'none';
    document.body.style.cursor = 'col-resize';
  });

  const stop = () => {
    if (!dragging) return;
    dragging = false;
    resizer.classList.remove('dragging');
    document.body.style.userSelect = '';
    document.body.style.cursor = '';
    const current = app.style.getPropertyValue('--viewer-width');
    if (current) saveStoredWidth(current);
  };

  window.addEventListener('pointermove', (e) => {
    if (!dragging) return;
    const maxWidth = Math.max(MIN_WIDTH, Math.floor(window.innerWidth * 0.7));
    const width = clamp(Math.floor(window.innerWidth - e.clientX), MIN_WIDTH, maxWidth);
    app.style.setProperty('--viewer-width', `${width}px`);
  });
  window.addEventListener('pointerup', stop);
  window.addEventListener('pointercancel', stop);
}

export function initViewerUI(options = {}) {
  deps = { ...deps, ...options };

  el('btnViewerClose')?.addEventListener('click', closeViewer);
  el('btnPdfPrev')?.addEventListener('click', () => goToPage(currentPage - 1));
  el('btnPdfNext')?.addEventListener('click', () => goToPage(currentPage + 1));
  el('pdfPageInput')?.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') {
      e.preventDefault();
      goToPage(Number(e.currentTarget.value));
      e.currentTarget.blur();
    }
  });
  el('pdfPageInput')?.addEventListener('change', (e) => {
    goToPage(Number(e.currentTarget.value));
  });

  el('btnPdfZoomOut')?.addEventListener('click', () => {
    const base = zoomMode === 'fit'
      ? (pageStates.get(currentPage)?.scale || 1.0)
      : manualScale;
    zoomMode = 'manual';
    manualScale = clamp(Math.round((base - ZOOM_STEP) * 100) / 100, MIN_ZOOM, MAX_ZOOM);
    relayoutPdfPages();
  });
  el('btnPdfZoomIn')?.addEventListener('click', () => {
    const base = zoomMode === 'fit'
      ? (pageStates.get(currentPage)?.scale || 1.0)
      : manualScale;
    zoomMode = 'manual';
    manualScale = clamp(Math.round((base + ZOOM_STEP) * 100) / 100, MIN_ZOOM, MAX_ZOOM);
    relayoutPdfPages();
  });
  el('btnPdfZoomFit')?.addEventListener('click', () => {
    zoomMode = 'fit';
    relayoutPdfPages();
  });

  bindResizer();

  const body = el('viewerBody');
  if (body && 'ResizeObserver' in window) {
    resizeObserver = new ResizeObserver(() => {
      if (!pdfDoc || zoomMode !== 'fit') return;
      clearTimeout(resizeTimer);
      resizeTimer = setTimeout(() => relayoutPdfPages(), 120);
    });
    resizeObserver.observe(body);
  }
}
