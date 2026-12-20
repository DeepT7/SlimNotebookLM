// Structured Brief -> Editable Draft -> DOCX/Markdown Export UI

const $ = (id) => document.getElementById(id);

let ctx = null; // { api, run, status, getSelectedPaths, getAllSources, getSelectedModel, renderMarkdown }
let presets = [];
let presetsLoaded = false;
let userEditedBrief = false;
let currentViewMode = 'split';
let modalSelectedPaths = new Set();

function setDocTab(tab) {
  const modal = $('docModal');
  if (!modal) return;
  modal.querySelectorAll('[data-doc-tab]').forEach((btn) => {
    const active = btn.dataset.docTab === tab;
    btn.classList.toggle('active', active);
    btn.setAttribute('aria-selected', active ? 'true' : 'false');
  });
  $('docPaneBrief').hidden = tab !== 'brief';
  $('docPaneEditor').hidden = tab !== 'editor';
}

function setViewMode(mode) {
  currentViewMode = mode;
  const grid = $('docEditorGrid');
  if (grid) {
    grid.classList.remove('view-split', 'view-edit', 'view-preview');
    grid.classList.add('view-' + mode);
  }
  $('docModal')?.querySelectorAll('[data-doc-view]').forEach((btn) => {
    btn.classList.toggle('active', btn.dataset.docView === mode);
  });
}

function updateSourceCount() {
  const countEl = $('docSourceCount');
  if (!countEl) return;
  const n = modalSelectedPaths.size;
  countEl.textContent = n === 0 ? 'No sources' : `${n} source${n === 1 ? '' : 's'}`;
}

function renderSourcesPicker() {
  const listEl = $('docSourcesList');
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

function setLanguageValue(lang) {
  const sel = $('docLanguage');
  if (!sel || !lang) return;
  const exists = [...sel.options].some((o) => o.value.toLowerCase() === lang.toLowerCase());
  if (!exists) {
    const opt = document.createElement('option');
    opt.value = lang;
    opt.textContent = lang;
    sel.appendChild(opt);
  }
  const match = [...sel.options].find((o) => o.value.toLowerCase() === lang.toLowerCase());
  if (match) sel.value = match.value;
}

function addFieldRow(key = '', value = '') {
  const tbody = $('docFieldsBody');
  if (!tbody) return;
  const tr = document.createElement('tr');
  tr.className = 'doc-field-row';

  const tdKey = document.createElement('td');
  const inKey = document.createElement('input');
  inKey.type = 'text';
  inKey.className = 'doc-field-key';
  inKey.placeholder = 'Field name (e.g. Client, Deadline)';
  inKey.value = key;
  tdKey.appendChild(inKey);

  const tdVal = document.createElement('td');
  const inVal = document.createElement('input');
  inVal.type = 'text';
  inVal.className = 'doc-field-val';
  inVal.placeholder = 'Value or constraint for the LLM';
  inVal.value = value;
  tdVal.appendChild(inVal);

  const tdDel = document.createElement('td');
  tdDel.className = 'doc-field-act';
  const delBtn = document.createElement('button');
  delBtn.type = 'button';
  delBtn.className = 'doc-field-del';
  delBtn.title = 'Remove field';
  delBtn.setAttribute('aria-label', 'Remove field');
  delBtn.textContent = '×';
  delBtn.addEventListener('click', () => tr.remove());
  tdDel.appendChild(delBtn);

  tr.append(tdKey, tdVal, tdDel);
  tbody.appendChild(tr);
}

function setFieldRows(rows) {
  const tbody = $('docFieldsBody');
  if (!tbody) return;
  tbody.innerHTML = '';
  const list = Array.isArray(rows) && rows.length ? rows : [{ key: '', value: '' }];
  list.forEach((item) => addFieldRow(item.key || '', item.value || ''));
}

function collectCustomFields() {
  const rows = [];
  document.querySelectorAll('#docFieldsBody tr.doc-field-row').forEach((tr) => {
    const key = tr.querySelector('.doc-field-key')?.value?.trim() || '';
    const value = tr.querySelector('.doc-field-val')?.value?.trim() || '';
    if (key || value) rows.push({ key, value });
  });
  return rows;
}

const DEFAULT_BRIEF_HINT = 'Drafts appear in the editor where you can freely refine before downloading.';

function setDocStatus(msg, isErr = false) {
  const el = $('docGenStatus');
  if (!el) return;
  el.textContent = msg || DEFAULT_BRIEF_HINT;
  el.classList.toggle('doc-status-err', Boolean(isErr));
}

function collectMetadata() {
  return {
    doc_type: $('docType')?.value || 'custom',
    title: $('docTitle')?.value?.trim() || '',
    language: $('docLanguage')?.value?.trim() || 'Auto',
    audience: $('docAudience')?.value?.trim() || '',
    tone: $('docTone')?.value?.trim() || '',
    length: $('docLength')?.value?.trim() || '',
    sections: $('docSections')?.value?.trim() || '',
  };
}

function applyPresetDefaults(presetId, force = false) {
  const preset = presets.find((p) => p.id === presetId) || presets[0];
  if (!preset) return;
  if (force || !userEditedBrief) {
    if ($('docSections')) $('docSections').value = preset.default_sections || '';
    if ($('docTone')) $('docTone').value = '';
    if ($('docLength')) $('docLength').value = '';
    setFieldRows(preset.default_fields || []);
  }
  const hint = $('docBriefHint');
  if (hint) hint.textContent = preset.description || '';
}

async function ensurePresets() {
  if (presetsLoaded || !ctx) return;
  try {
    const data = await ctx.api('/api/documents/presets');
    presets = data.presets || [];
    const sel = $('docType');
    if (sel && presets.length) {
      sel.innerHTML = '';
      presets.forEach((p) => {
        const opt = document.createElement('option');
        opt.value = p.id;
        opt.textContent = p.name;
        sel.appendChild(opt);
      });
      applyPresetDefaults(sel.value, true);
    }
    presetsLoaded = true;
  } catch (e) {
    ctx.status(e.message || 'Could not load document presets', true);
  }
}

function renderPreview() {
  const preview = $('docPreview');
  const ta = $('docMarkdown');
  if (!preview || !ta || !ctx) return;
  const raw = ta.value || '';
  preview.innerHTML = raw.trim()
    ? ctx.renderMarkdown(raw)
    : '<p class="muted">Generated document will appear here for editing and export.</p>';
}

async function handleAutofill(btn) {
  const paths = [...modalSelectedPaths];
  setDocStatus('Analyzing selected docs…');
  const ok = await ctx.run(btn, 'Brief auto-filled from sources', async () => {
    try {
      const res = await ctx.api('/api/documents/autofill', {
        method: 'POST',
        body: {
          paths,
          doc_type: $('docType')?.value || 'custom',
          model: ctx.getSelectedModel() || null,
        },
      });
      if (res.title && $('docTitle')) $('docTitle').value = res.title;
      if (res.language) setLanguageValue(res.language);
      if (res.audience && $('docAudience')) $('docAudience').value = res.audience;
      if (res.tone && $('docTone')) $('docTone').value = res.tone;
      if (res.sections && $('docSections')) $('docSections').value = res.sections;
      if (Array.isArray(res.custom_fields) && res.custom_fields.length) {
        setFieldRows(res.custom_fields);
      }
      userEditedBrief = true;
    } catch (err) {
      setDocStatus(err?.message || 'Auto-fill failed', true);
      throw err;
    }
  });
  if (ok) setDocStatus('Brief auto-filled from sources.');
}

async function handleGenerate(btn) {
  const paths = [...modalSelectedPaths];
  setDocStatus('Generating draft…');
  const ok = await ctx.run(btn, 'Draft ready — edit or export', async () => {
    try {
      const res = await ctx.api('/api/documents/generate', {
        method: 'POST',
        body: {
          paths,
          metadata: collectMetadata(),
          custom_fields: collectCustomFields(),
          instructions: $('docInstructions')?.value?.trim() || '',
          model: ctx.getSelectedModel() || null,
        },
      });
      if (res.title && $('docTitle') && !$('docTitle').value.trim()) {
        $('docTitle').value = res.title;
      }
      if ($('docMarkdown')) $('docMarkdown').value = res.markdown || '';
      renderPreview();
      setDocTab('editor');
    } catch (err) {
      setDocStatus(err?.message || 'Generation failed', true);
      throw err;
    }
  });
  if (ok) setDocStatus(DEFAULT_BRIEF_HINT);
}

async function handleExport(btn, format) {
  const markdown = $('docMarkdown')?.value || '';
  if (!markdown.trim()) {
    ctx.status('Generate or write content before exporting.', true);
    return;
  }
  await ctx.run(btn, `Exported .${format}`, async () => {
    const res = await fetch('/api/documents/export', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        format,
        markdown,
        metadata: collectMetadata(),
        custom_fields: collectCustomFields(),
      }),
    });
    if (!res.ok) {
      let msg = res.statusText || `HTTP ${res.status}`;
      try {
        const err = await res.json();
        if (err?.detail) msg = err.detail;
      } catch {
        // ignore JSON parse error
      }
      throw new Error(msg);
    }
    const blob = await res.blob();
    const disp = res.headers.get('Content-Disposition') || '';
    const match = disp.match(/filename="?([^";]+)"?/i);
    const filename = match ? match[1] : `document.${format}`;
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  });
}

export async function openDocumentModal() {
  const modal = $('docModal');
  if (!modal || !ctx) return;
  modalSelectedPaths = new Set(ctx.getSelectedPaths());
  updateSourceCount();
  renderSourcesPicker();
  const picker = $('docSourcesPicker');
  if (picker) picker.hidden = true;
  const imgPicker = $('docImagePicker');
  if (imgPicker) imgPicker.hidden = true;
  $('btnDocSources')?.setAttribute('aria-expanded', 'false');
  modal.hidden = false;
  const startTab = $('docMarkdown')?.value?.trim() ? 'editor' : 'brief';
  setDocTab(startTab);
  await ensurePresets();
  renderPreview();
  if (startTab === 'brief') $('docInstructions')?.focus();
}

export function initDocumentsUI(deps) {
  ctx = deps;
  const modal = $('docModal');
  if (!modal) return;

  modal.addEventListener('click', (e) => {
    if (e.target.closest('[data-close]')) {
      modal.hidden = true;
      return;
    }
    const tabBtn = e.target.closest('[data-doc-tab]');
    if (tabBtn) {
      setDocTab(tabBtn.dataset.docTab);
      if (tabBtn.dataset.docTab === 'editor') renderPreview();
      return;
    }
    const viewBtn = e.target.closest('[data-doc-view]');
    if (viewBtn) {
      setViewMode(viewBtn.dataset.docView);
    }
  });

  $('docType')?.addEventListener('change', (e) => {
    applyPresetDefaults(e.target.value, true);
    userEditedBrief = false;
  });

  ['docTitle', 'docLength', 'docAudience', 'docTone', 'docSections', 'docInstructions'].forEach((id) => {
    $(id)?.addEventListener('input', () => {
      userEditedBrief = true;
    });
  });

  $('docFieldsBody')?.addEventListener('input', () => {
    userEditedBrief = true;
  });

  $('btnDocSources')?.addEventListener('click', () => {
    const picker = $('docSourcesPicker');
    if (!picker) return;
    const willOpen = picker.hidden;
    picker.hidden = !willOpen;
    $('btnDocSources')?.setAttribute('aria-expanded', willOpen ? 'true' : 'false');
    if (willOpen) renderSourcesPicker();
  });

  $('btnDocSrcAll')?.addEventListener('click', () => {
    const all = ctx.getAllSources ? ctx.getAllSources() : ctx.getSelectedPaths();
    modalSelectedPaths = new Set(all);
    updateSourceCount();
    renderSourcesPicker();
  });

  $('btnDocSrcNone')?.addEventListener('click', () => {
    modalSelectedPaths.clear();
    updateSourceCount();
    renderSourcesPicker();
  });

  $('btnDocAddField')?.addEventListener('click', () => {
    addFieldRow('', '');
    const inputs = $('docFieldsBody')?.querySelectorAll('.doc-field-key');
    inputs?.[inputs.length - 1]?.focus();
  });

  $('btnDocAutofill')?.addEventListener('click', (e) => handleAutofill(e.currentTarget));
  $('btnDocGenerate')?.addEventListener('click', (e) => handleGenerate(e.currentTarget));
  $('docMarkdown')?.addEventListener('input', renderPreview);

  const insertAtCursor = (snippet) => {
    const ta = $('docMarkdown');
    if (!ta) return;
    const start = ta.selectionStart ?? ta.value.length;
    const end = ta.selectionEnd ?? ta.value.length;
    ta.value = ta.value.slice(0, start) + snippet + ta.value.slice(end);
    const pos = start + snippet.length;
    ta.focus();
    ta.setSelectionRange(pos, pos);
    renderPreview();
  };

  const loadImagePicker = async () => {
    const grid = $('docImageGrid');
    if (!grid || !ctx) return;
    grid.innerHTML = '<div class="muted">Loading extracted figures…</div>';
    try {
      const pathsParam = [...modalSelectedPaths].join(',');
      const url = '/api/documents/images' + (pathsParam ? '?paths=' + encodeURIComponent(pathsParam) : '');
      const res = await ctx.api(url);
      const imgs = res.images || [];
      grid.innerHTML = '';
      if (!imgs.length) {
        grid.innerHTML = '<div class="muted">No extracted images found in the selected sources.</div>';
        return;
      }
      imgs.forEach((img) => {
        const card = document.createElement('button');
        card.type = 'button';
        card.className = 'doc-image-card';
        const thumb = document.createElement('img');
        thumb.src = img.url;
        thumb.alt = img.caption || img.file_name || 'Figure';
        thumb.loading = 'lazy';
        const cap = document.createElement('span');
        cap.className = 'doc-image-cap';
        const label = img.caption || img.file_name || 'Figure';
        cap.textContent = label;
        cap.title = `${label} (${img.file_name || img.path || ''})`;
        card.append(thumb, cap);
        card.addEventListener('click', () => {
          const safeAlt = (img.caption || img.file_name || 'Figure').replace(/[\[\]]/g, '');
          insertAtCursor(`\n\n![${safeAlt}](${img.url})\n\n`);
          const imgPicker = $('docImagePicker');
          if (imgPicker) imgPicker.hidden = true;
        });
        grid.appendChild(card);
      });
    } catch (err) {
      grid.innerHTML = `<div class="doc-status-err">${err?.message || 'Failed to load images'}</div>`;
    }
  };

  $('btnDocInsertImg')?.addEventListener('click', () => {
    const imgPicker = $('docImagePicker');
    if (!imgPicker) return;
    const willOpen = imgPicker.hidden;
    imgPicker.hidden = !willOpen;
    if (willOpen) loadImagePicker();
  });

  $('btnDocImgClose')?.addEventListener('click', () => {
    const imgPicker = $('docImagePicker');
    if (imgPicker) imgPicker.hidden = true;
  });

  $('btnDocCopy')?.addEventListener('click', async () => {
    const text = $('docMarkdown')?.value || '';
    if (!text.trim()) return;
    try {
      await navigator.clipboard.writeText(text);
      ctx.status('Copied Markdown to clipboard');
    } catch {
      ctx.status('Clipboard copy failed', true);
    }
  });

  $('btnDocExportMd')?.addEventListener('click', (e) => handleExport(e.currentTarget, 'md'));
  $('btnDocExportDocx')?.addEventListener('click', (e) => handleExport(e.currentTarget, 'docx'));

  setViewMode(currentViewMode);
}
