import { useCallback, useEffect, useRef, useState } from 'react';
import { api, copyTextToClipboard, downloadFile, errMsg } from '../api';
import type { CustomField, DocImage, DocumentPreset, StatusFn } from '../types';
import { MarkdownView } from './MarkdownView';
import { Modal } from './Modal';
import { SourcePickerBar } from './SourcePickerBar';

const DEFAULT_HINT = 'Drafts appear in the editor where you can freely refine before downloading.';
const TABS = [
  { id: 'brief', label: '1. Brief & Metadata' },
  { id: 'editor', label: '2. Edit & Export' },
];

interface Props {
  open: boolean; onClose: () => void; allSources: string[];
  selectedPaths: string[]; selectedModel: string; status: StatusFn;
}

export function DocumentsModal({ open, onClose, allSources, selectedPaths, selectedModel, status }: Props) {
  const [tab, setTab] = useState('brief');
  const [presets, setPresets] = useState<DocumentPreset[]>([]);
  const [presetsLoaded, setPresetsLoaded] = useState(false);

  const [meta, setMeta] = useState({ doc_type: '', title: '', language: 'English', length: '', audience: '', tone: '', sections: '' });
  const [languages, setLanguages] = useState(['English', 'Vietnamese']);
  const [instructions, setInstructions] = useState('');
  const [fields, setFields] = useState<CustomField[]>([{ key: '', value: '' }]);
  const [briefHint, setBriefHint] = useState('');
  const [genStatus, setGenStatus] = useState({ text: DEFAULT_HINT, err: false });

  const [modalPaths, setModalPaths] = useState<Set<string>>(new Set());
  const [pickerOpen, setPickerOpen] = useState(false);
  const [markdown, setMarkdown] = useState('');
  const [viewMode, setViewMode] = useState<'split' | 'edit' | 'preview'>('split');

  const [imgPickerOpen, setImgPickerOpen] = useState(false);
  const [images, setImages] = useState<DocImage[]>([]);
  const [busy, setBusy] = useState<string | null>(null);

  const instructionsRef = useRef<HTMLTextAreaElement | null>(null);
  const mdRef = useRef<HTMLTextAreaElement | null>(null);

  const applyPreset = useCallback((p?: DocumentPreset) => {
    if (!p) return;
    setBriefHint(p.description || '');
    setMeta((m) => ({ ...m, doc_type: p.id, sections: (p.default_sections || []).join(', ') }));
    const defs = p.default_fields || [];
    setFields(defs.length ? defs.map((f) => ({ key: f.key, value: f.value })) : [{ key: '', value: '' }]);
  }, []);

  useEffect(() => {
    if (!open) return;
    setModalPaths(new Set(selectedPaths));
    setPickerOpen(false);
    setImgPickerOpen(false);
    if (markdown.trim()) setTab('editor');
    else { setTab('brief'); setTimeout(() => instructionsRef.current?.focus(), 0); }

    if (!presetsLoaded) {
      api<{ presets?: DocumentPreset[] }>('/api/documents/presets')
        .then((res) => {
          const list = res.presets || [];
          setPresets(list);
          setPresetsLoaded(true);
          if (list.length) applyPreset(list[0]);
        })
        .catch((e) => status(errMsg(e, 'Failed to load presets'), true));
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);

  const setLang = (val: string) => {
    const clean = val.trim();
    if (!clean) return;
    const hit = languages.find((l) => l.toLowerCase() === clean.toLowerCase());
    if (!hit) setLanguages((p) => [...p, clean]);
    setMeta((m) => ({ ...m, language: hit || clean }));
  };

  const collectFields = () => fields.filter((f) => f.key.trim() || f.value.trim()).map((f) => ({ key: f.key.trim(), value: f.value.trim() }));
  const collectMeta = () => Object.fromEntries(Object.entries(meta).map(([k, v]) => [k, v.trim()]));

  const handleAutofill = async () => {
    const paths = Array.from(modalPaths);
    if (!paths.length) { status('Select at least one source first', true); return; }
    setBusy('auto');
    try {
      const res = await api<{ title?: string; language?: string; audience?: string; tone?: string; sections?: string; custom_fields?: CustomField[] }>(
        '/api/documents/autofill',
        { method: 'POST', body: { paths, doc_type: meta.doc_type, model: selectedModel || null } },
      );
      setMeta((m) => ({
        ...m,
        title: res.title || m.title, audience: res.audience || m.audience,
        tone: res.tone || m.tone, sections: res.sections || m.sections,
      }));
      if (res.language) setLang(res.language);
      if (res.custom_fields?.length) setFields(res.custom_fields.map((f) => ({ key: f.key, value: f.value })));
      status('Metadata extracted from documents');
    } catch (e) { status(errMsg(e, 'Auto-fill failed'), true); }
    finally { setBusy(null); }
  };

  const handleGenerate = async () => {
    setBusy('gen');
    setGenStatus({ text: 'Generating document…', err: false });
    try {
      const res = await api<{ title?: string; markdown?: string }>('/api/documents/generate', {
        method: 'POST',
        body: { paths: Array.from(modalPaths), metadata: collectMeta(), custom_fields: collectFields(), instructions: instructions.trim(), model: selectedModel || null },
      });
      if (!meta.title.trim() && res.title) setMeta((m) => ({ ...m, title: res.title! }));
      setMarkdown(res.markdown || '');
      setGenStatus({ text: DEFAULT_HINT, err: false });
      setTab('editor');
      status('Document generated');
    } catch (e) {
      const msg = errMsg(e, 'Generation failed');
      setGenStatus({ text: msg, err: true });
      status(msg, true);
    } finally { setBusy(null); }
  };

  const handleToggleImages = async () => {
    if (imgPickerOpen) { setImgPickerOpen(false); return; }
    setImgPickerOpen(true);
    setBusy('imgs');
    try {
      const paths = Array.from(modalPaths);
      const url = paths.length ? `/api/documents/images?paths=${encodeURIComponent(paths.join(','))}` : '/api/documents/images';
      setImages((await api<{ images?: DocImage[] }>(url)).images || []);
    } catch (e) { status(errMsg(e, 'Could not load images'), true); setImages([]); }
    finally { setBusy(null); }
  };

  const handleInsertImage = (img: DocImage) => {
    const snippet = `\n\n![${(img.caption || img.file_name || 'Figure').replace(/[[\]]/g, '')}](${img.url})\n\n`;
    const ta = mdRef.current;
    if (ta) {
      const start = ta.selectionStart ?? markdown.length;
      const end = ta.selectionEnd ?? markdown.length;
      setMarkdown(markdown.slice(0, start) + snippet + markdown.slice(end));
      setTimeout(() => { ta.focus(); ta.selectionStart = ta.selectionEnd = start + snippet.length; }, 0);
    } else setMarkdown((p) => p + snippet);
    setImgPickerOpen(false);
  };

  const handleExport = async (format: 'md' | 'docx') => {
    if (!markdown.trim()) { status('Generate or write some content first', true); return; }
    setBusy(format);
    try {
      await downloadFile('/api/documents/export', { format, markdown, metadata: collectMeta(), custom_fields: collectFields() }, `document.${format}`);
      status(`Downloaded .${format}`);
    } catch (e) { status(errMsg(e, 'Export failed'), true); }
    finally { setBusy(null); }
  };

  const metaInputs: { key: keyof typeof meta; label: string; placeholder: string; span?: boolean }[] = [
    { key: 'title', label: 'Title', placeholder: 'Document title', span: true },
    { key: 'length', label: 'Target Length', placeholder: 'e.g. 2 pages, 500 words, 1500 chars…' },
    { key: 'audience', label: 'Audience', placeholder: 'e.g. Executive leadership, Engineering' },
    { key: 'tone', label: 'Tone', placeholder: 'e.g. Formal, concise, persuasive' },
    { key: 'sections', label: 'Required Sections / Outline', placeholder: 'Comma-separated section titles', span: true },
  ];

  return (
    <Modal open={open} onClose={onClose} title="Write Document" size="xl" tabs={TABS} activeTab={tab} onTabChange={setTab} bodyClassName="doc-modal-body">
      {tab === 'brief' ? (
        <div>
          <SourcePickerBar
            langId="docLanguage" language={meta.language} languages={languages} onLanguageChange={setLang}
            sources={allSources.length ? allSources : selectedPaths} selected={modalPaths} onChange={setModalPaths}
            open={pickerOpen} onToggleOpen={() => setPickerOpen((v) => !v)} label="Select sources for this document"
          />
          <div className="doc-prompt-wrap">
            <label htmlFor="docInstructions" className="doc-nlm-label">Describe the document you want to create</label>
            <textarea
              ref={instructionsRef} id="docInstructions" className="doc-prompt-box" rows={5} value={instructions}
              placeholder={'For example:\nCreate a formal competitive review of the 2026 market. The tone should be analytical and strategic, focusing on key metrics and recommendations.'}
              onChange={(e) => setInstructions(e.target.value)}
            />
          </div>

          <details className="settings-collapse doc-advanced">
            <summary className="settings-collapse-head">Advanced (metadata, preset &amp; key fields)</summary>
            <div className="settings-collapse-body">
              <div className="doc-top-bar">
                <label className="doc-type-label"><span>Document Type</span>
                  <select value={meta.doc_type} onChange={(e) => applyPreset(presets.find((p) => p.id === e.target.value))}>
                    {presets.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
                  </select>
                </label>
                <button type="button" className={`ghost${busy === 'auto' ? ' loading' : ''}`} disabled={busy === 'auto'} onClick={() => void handleAutofill()}>Auto-fill from docs</button>
              </div>
              {briefHint && <p className="muted settings-note">{briefHint}</p>}
              <div className="doc-meta-grid">
                {metaInputs.map((f) => (
                  <label key={f.key} className={`field-col${f.span ? ' field-span-2' : ''}`}>
                    <span>{f.label}</span>
                    <input type="text" value={meta[f.key]} placeholder={f.placeholder} onChange={(e) => setMeta((m) => ({ ...m, [f.key]: e.target.value }))} />
                  </label>
                ))}
              </div>
              <div className="doc-fields-section">
                <div className="section-head-row">
                  <div>
                    <h4>Metadata &amp; Key Fields Table</h4>
                    <p className="muted settings-note">Fill domain facts, constraints, or specs before sending to the LLM.</p>
                  </div>
                  <button type="button" className="small ghost" onClick={() => setFields((p) => [...p, { key: '', value: '' }])}>+ Add field</button>
                </div>
                <table className="doc-fields-table">
                  <thead><tr><th>Field</th><th>Value</th><th aria-label="Remove" /></tr></thead>
                  <tbody>
                    {fields.map((f, i) => (
                      <tr key={i}>
                        <td><input type="text" value={f.key} placeholder="Key" onChange={(e) => setFields((p) => p.map((r, j) => (j === i ? { ...r, key: e.target.value } : r)))} /></td>
                        <td><input type="text" value={f.value} placeholder="Value" onChange={(e) => setFields((p) => p.map((r, j) => (j === i ? { ...r, value: e.target.value } : r)))} /></td>
                        <td><button type="button" className="ghost small doc-field-del" aria-label="Remove field" onClick={() => setFields((p) => { const n = p.filter((_, j) => j !== i); return n.length ? n : [{ key: '', value: '' }]; })}>×</button></td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          </details>

          <div className="doc-brief-footer">
            <span className={`muted settings-note${genStatus.err ? ' doc-status-err' : ''}`}>{genStatus.text}</span>
            <button type="button" className={busy === 'gen' ? 'loading' : ''} disabled={busy === 'gen'} onClick={() => void handleGenerate()}>Generate</button>
          </div>
        </div>
      ) : (
        <div className="doc-pane-editor">
          <div className="doc-editor-toolbar">
            <div className="doc-view-switch" role="group" aria-label="Editor view mode">
              {(['split', 'edit', 'preview'] as const).map((m) => (
                <button key={m} type="button" className={`filter-pill${viewMode === m ? ' active' : ''}`} onClick={() => setViewMode(m)}>
                  {m[0].toUpperCase() + m.slice(1)}
                </button>
              ))}
            </div>
            <div className="doc-editor-actions">
              <button type="button" className="ghost small" onClick={() => void handleToggleImages()}>Insert Image</button>
              <button type="button" className="ghost small" onClick={async () => { const ok = await copyTextToClipboard(markdown); status(ok ? 'Markdown copied' : 'Copy failed', !ok); }}>Copy</button>
              <button type="button" className={`ghost small${busy === 'md' ? ' loading' : ''}`} disabled={busy === 'md'} onClick={() => void handleExport('md')}>Download .md</button>
              <button type="button" className={`small${busy === 'docx' ? ' loading' : ''}`} disabled={busy === 'docx'} onClick={() => void handleExport('docx')}>Download .docx</button>
            </div>
          </div>

          {imgPickerOpen && (
            <div className="doc-image-picker">
              <div className="doc-sources-picker-head">
                <span className="muted">Click an extracted figure from <code>data/index</code> to insert it at the cursor</span>
                <button type="button" className="ghost small" onClick={() => setImgPickerOpen(false)}>Close</button>
              </div>
              <div className="doc-image-grid">
                {busy === 'imgs' ? <div className="muted">Loading figures…</div>
                  : images.length ? images.map((img, i) => (
                    <button key={`${img.url}-${i}`} type="button" className="doc-image-card" onClick={() => handleInsertImage(img)}>
                      <img src={img.url} alt={img.caption || img.file_name || 'Figure'} loading="lazy" />
                      <span>{img.caption || img.file_name || 'Figure'}</span>
                    </button>
                  )) : <div className="muted">No extracted figures found for the selected sources.</div>}
              </div>
            </div>
          )}

          <div className={`doc-editor-grid view-${viewMode}`}>
            {viewMode !== 'preview' && (
              <textarea ref={mdRef} className="doc-markdown" spellCheck value={markdown} placeholder="Write or edit Markdown here…" onChange={(e) => setMarkdown(e.target.value)} />
            )}
            {viewMode !== 'edit' && <div className="doc-preview"><MarkdownView content={markdown} /></div>}
          </div>
        </div>
      )}
    </Modal>
  );
}
