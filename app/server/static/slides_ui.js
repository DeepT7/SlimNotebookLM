// Grounded Slide Deck Generator -> Themed 16:9 Preview -> PPTX Download UI

const $ = (id) => document.getElementById(id);

let ctx = null; // { api, run, status, getSelectedPaths, getAllSources, getSelectedModel, escapeHtml }
let themes = [];
let themesLoaded = false;
let currentDeck = null;
let currentThemeId = 'clean_light';
let modalSelectedPaths = new Set();

const DEFAULT_SLIDES_HINT = 'Preview generated slides before downloading as PowerPoint (.pptx).';

function setSlidesTab(tab) {
  const modal = $('slidesModal');
  if (!modal) return;
  modal.querySelectorAll('[data-slides-tab]').forEach((btn) => {
    const active = btn.dataset.slidesTab === tab;
    btn.classList.toggle('active', active);
    btn.setAttribute('aria-selected', active ? 'true' : 'false');
  });
  if ($('slidesPaneBrief')) $('slidesPaneBrief').hidden = tab !== 'brief';
  if ($('slidesPanePreview')) $('slidesPanePreview').hidden = tab !== 'preview';
}

function setSlidesStatus(msg, isErr = false) {
  const el = $('slidesGenStatus');
  if (!el) return;
  el.textContent = msg || DEFAULT_SLIDES_HINT;
  el.classList.toggle('doc-status-err', Boolean(isErr));
}

function updateSourceCount() {
  const countEl = $('slidesSourceCount');
  if (!countEl) return;
  const n = modalSelectedPaths.size;
  countEl.textContent = n === 0 ? 'No sources' : `${n} source${n === 1 ? '' : 's'}`;
}

function renderSourcesPicker() {
  const listEl = $('slidesSourcesList');
  if (!listEl || !ctx) return;
  const all = ctx.getAllSources ? ctx.getAllSources() : ctx.getSelectedPaths();
  listEl.innerHTML = '';
  if (!all.length) {
    const empty = document.createElement('div');
    empty.className = 'muted';
    empty.textContent = 'No indexed files in this folder yet.';
    listEl.appendChild(empty);
    return;
  }
  all.forEach((relPath) => {
    const label = document.createElement('label');
    label.className = 'doc-source-item';
    const cb = document.createElement('input');
    cb.type = 'checkbox';
    cb.value = relPath;
    cb.checked = modalSelectedPaths.has(relPath);
    cb.addEventListener('change', () => {
      if (cb.checked) modalSelectedPaths.add(relPath);
      else modalSelectedPaths.delete(relPath);
      updateSourceCount();
    });
    const text = document.createElement('span');
    text.textContent = relPath;
    text.title = relPath;
    label.append(cb, text);
    listEl.appendChild(label);
  });
}

function getThemeById(id) {
  return themes.find((t) => t.id === id) || themes[0] || {
    id: 'clean_light',
    name: 'Clean Light',
    colors: {
      bg: '#FFFFFF',
      surface: '#F3F4F6',
      text: '#111827',
      muted: '#4B5563',
      accent: '#2563EB',
      border: '#E5E7EB',
      accent_text: '#FFFFFF',
    },
  };
}

function syncThemeSelects(themeId) {
  currentThemeId = themeId;
  if ($('slidesTheme') && $('slidesTheme').value !== themeId) $('slidesTheme').value = themeId;
  if ($('slidesPreviewTheme') && $('slidesPreviewTheme').value !== themeId) $('slidesPreviewTheme').value = themeId;
}

async function ensureThemes() {
  if (themesLoaded || !ctx) return;
  try {
    const data = await ctx.api('/api/slides/themes');
    themes = data.themes || [];
    const populate = (selId) => {
      const sel = $(selId);
      if (!sel || !themes.length) return;
      sel.innerHTML = '';
      themes.forEach((t) => {
        const opt = document.createElement('option');
        opt.value = t.id;
        opt.textContent = t.name;
        sel.appendChild(opt);
      });
      sel.value = currentThemeId && themes.some((t) => t.id === currentThemeId) ? currentThemeId : themes[0].id;
    };
    populate('slidesTheme');
    populate('slidesPreviewTheme');
    if (themes.length && !themes.some((t) => t.id === currentThemeId)) {
      currentThemeId = themes[0].id;
    }
    themesLoaded = true;
  } catch (e) {
    ctx.status(e.message || 'Could not load slide themes', true);
  }
}

function fmtText(raw) {
  const esc = ctx.escapeHtml(String(raw || ''));
  return esc.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
}

function renderBulletsHtml(items) {
  if (!Array.isArray(items) || !items.length) return '';
  return `<ul class="slide-bullets">${items.map((b) => `<li>${fmtText(b)}</li>`).join('')}</ul>`;
}

function renderSlideBody(slide) {
  const layout = slide.layout || 'bullets';
  const heading = fmtText(slide.heading || '');
  const subtitle = fmtText(slide.subtitle || '');

  if (layout === 'title' || layout === 'section') {
    return `
      <div class="slide-layout-${layout}">
        <div class="slide-${layout}-stripe"></div>
        <div class="slide-title-content">
          <div class="slide-accent-bar"></div>
          <h4>${heading}</h4>
          ${subtitle ? `<p>${subtitle}</p>` : ''}
        </div>
      </div>`;
  }

  const headHtml = `
    <div class="slide-card-head">
      <h4>${heading}</h4>
      <div class="slide-head-rule"></div>
    </div>`;

  if (layout === 'two_column') {
    return `
      ${headHtml}
      <div class="slide-two-col">
        <div class="slide-surface-card">
          <h5>${fmtText(slide.left_title || 'Overview')}</h5>
          ${renderBulletsHtml(slide.left_bullets)}
        </div>
        <div class="slide-surface-card">
          <h5>${fmtText(slide.right_title || 'Details')}</h5>
          ${renderBulletsHtml(slide.right_bullets)}
        </div>
      </div>`;
  }

  if (layout === 'image_right' && slide.image_url) {
    const caption = slide.caption ? `<div class="slide-img-cap">${fmtText(slide.caption)}</div>` : '';
    return `
      ${headHtml}
      <div class="slide-image-layout">
        <div>${renderBulletsHtml(slide.bullets)}</div>
        <div class="slide-img-col">
          <div class="slide-img-frame">
            <img src="${ctx.escapeHtml(slide.image_url)}" alt="${ctx.escapeHtml(slide.caption || slide.heading || 'Figure')}" loading="lazy">
          </div>
          ${caption}
        </div>
      </div>`;
  }

  if (layout === 'table' && slide.table && (slide.table.headers?.length || slide.table.rows?.length)) {
    const headers = slide.table.headers || [];
    const rows = slide.table.rows || [];
    const ths = headers.map((h) => `<th>${fmtText(h)}</th>`).join('');
    const trs = rows
      .map((r) => `<tr>${r.map((c) => `<td>${fmtText(c)}</td>`).join('')}</tr>`)
      .join('');
    return `
      ${headHtml}
      <div class="slide-table-wrap">
        <table class="slide-table">
          <thead><tr>${ths}</tr></thead>
          <tbody>${trs}</tbody>
        </table>
      </div>`;
  }

  if (layout === 'key_takeaways') {
    const items = (slide.bullets || []).slice(0, 6);
    const gridCls = items.length <= 3 ? 'slide-takeaways stack' : 'slide-takeaways grid';
    const cards = items
      .map(
        (t, idx) => `
          <div class="slide-takeaway-card">
            <span class="slide-badge">${idx + 1}</span>
            <span>${fmtText(t)}</span>
          </div>`
      )
      .join('');
    return `${headHtml}<div class="${gridCls}">${cards}</div>`;
  }

  return `${headHtml}${renderBulletsHtml(slide.bullets?.length ? slide.bullets : (slide.subtitle ? [slide.subtitle] : []))}`;
}

function renderPreview() {
  const listEl = $('slidesPreviewList');
  const metaEl = $('slidesPreviewMeta');
  if (!listEl || !ctx) return;

  if (!currentDeck || !Array.isArray(currentDeck.slides) || !currentDeck.slides.length) {
    if (metaEl) metaEl.textContent = 'No slides generated yet.';
    listEl.innerHTML = '<div class="muted slides-empty">Generate a slide deck from the Brief tab to preview and download it as .pptx.</div>';
    return;
  }

  const theme = getThemeById(currentThemeId);
  const c = theme.colors || {};
  const styleVars = `--sl-bg:${c.bg};--sl-surface:${c.surface};--sl-text:${c.text};--sl-muted:${c.muted};--sl-accent:${c.accent};--sl-border:${c.border};--sl-accent-text:${c.accent_text};`;
  const total = currentDeck.slides.length;
  if (metaEl) {
    metaEl.textContent = `${currentDeck.title || 'Presentation'} · ${total} slide${total === 1 ? '' : 's'}`;
  }

  listEl.innerHTML = currentDeck.slides
    .map((slide, idx) => {
      const num = idx + 1;
      const layoutLabel = String(slide.layout || 'bullets').replace(/_/g, ' ');
      const notesHtml = slide.speaker_notes
        ? `<details class="slide-notes"><summary>Speaker notes</summary><p>${fmtText(slide.speaker_notes)}</p></details>`
        : '';
      return `
        <article class="slide-preview-item">
          <div class="slide-item-meta">
            <span>Slide ${num} / ${total}</span>
            <span class="slide-layout-pill">${ctx.escapeHtml(layoutLabel)}</span>
          </div>
          <div class="slide-card" style="${styleVars}">
            <div class="slide-card-body">
              ${renderSlideBody(slide)}
            </div>
            ${slide.layout !== 'title' ? `<div class="slide-num">${num} / ${total}</div>` : ''}
          </div>
          ${notesHtml}
        </article>`;
    })
    .join('');
}

async function handleGenerate(btn) {
  const paths = [...modalSelectedPaths];
  const rawCount = $('slidesCount')?.value?.trim();
  const parsedCount = rawCount ? parseInt(rawCount, 10) : null;
  const themeId = $('slidesTheme')?.value || currentThemeId || 'clean_light';

  setSlidesStatus('Generating slides…');
  const ok = await ctx.run(btn, 'Slides ready — preview or download', async () => {
    try {
      const res = await ctx.api('/api/slides/generate', {
        method: 'POST',
        body: {
          paths,
          instructions: $('slidesInstructions')?.value?.trim() || '',
          language: $('slidesLanguage')?.value || 'English',
          theme: themeId,
          slide_count: Number.isFinite(parsedCount) && parsedCount >= 3 ? parsedCount : null,
          audience: $('slidesAudience')?.value?.trim() || '',
          include_notes: Boolean($('slidesNotes')?.checked),
          model: ctx.getSelectedModel() || null,
        },
      });
      currentDeck = res.deck || null;
      syncThemeSelects(res.theme || themeId);
      renderPreview();
      setSlidesTab('preview');
    } catch (err) {
      setSlidesStatus(err?.message || 'Generation failed', true);
      throw err;
    }
  });
  if (ok) setSlidesStatus(DEFAULT_SLIDES_HINT);
}

async function handleExport(btn) {
  if (!currentDeck || !currentDeck.slides?.length) {
    ctx.status('Generate a slide deck before downloading.', true);
    return;
  }
  const themeId = $('slidesPreviewTheme')?.value || currentThemeId || 'clean_light';
  await ctx.run(btn, 'Downloaded .pptx', () =>
    ctx.downloadFile('/api/slides/export', { deck: currentDeck, theme: themeId }, 'slides.pptx')
  );
}

export async function openSlidesModal() {
  const modal = $('slidesModal');
  if (!modal || !ctx) return;
  modalSelectedPaths = new Set(ctx.getSelectedPaths());
  updateSourceCount();
  renderSourcesPicker();
  const picker = $('slidesSourcesPicker');
  if (picker) picker.hidden = true;
  $('btnSlidesSources')?.setAttribute('aria-expanded', 'false');
  modal.hidden = false;
  const startTab = currentDeck?.slides?.length ? 'preview' : 'brief';
  setSlidesTab(startTab);
  await ensureThemes();
  renderPreview();
  if (startTab === 'brief') $('slidesInstructions')?.focus();
}

export function initSlidesUI(deps) {
  ctx = deps;
  const modal = $('slidesModal');
  if (!modal) return;

  modal.addEventListener('click', (e) => {
    if (e.target.closest('[data-close]')) {
      modal.hidden = true;
      return;
    }
    const tabBtn = e.target.closest('[data-slides-tab]');
    if (tabBtn) {
      setSlidesTab(tabBtn.dataset.slidesTab);
      if (tabBtn.dataset.slidesTab === 'preview') renderPreview();
    }
  });

  $('btnSlidesSources')?.addEventListener('click', () => {
    const picker = $('slidesSourcesPicker');
    if (!picker) return;
    const willOpen = picker.hidden;
    picker.hidden = !willOpen;
    $('btnSlidesSources')?.setAttribute('aria-expanded', willOpen ? 'true' : 'false');
    if (willOpen) renderSourcesPicker();
  });

  $('btnSlidesSrcAll')?.addEventListener('click', () => {
    const all = ctx.getAllSources ? ctx.getAllSources() : ctx.getSelectedPaths();
    modalSelectedPaths = new Set(all);
    updateSourceCount();
    renderSourcesPicker();
  });

  $('btnSlidesSrcNone')?.addEventListener('click', () => {
    modalSelectedPaths.clear();
    updateSourceCount();
    renderSourcesPicker();
  });

  $('slidesTheme')?.addEventListener('change', (e) => {
    syncThemeSelects(e.target.value);
    renderPreview();
  });

  $('slidesPreviewTheme')?.addEventListener('change', (e) => {
    syncThemeSelects(e.target.value);
    renderPreview();
  });

  $('btnSlidesGenerate')?.addEventListener('click', (e) => handleGenerate(e.currentTarget));
  $('btnSlidesExport')?.addEventListener('click', (e) => handleExport(e.currentTarget));
}
