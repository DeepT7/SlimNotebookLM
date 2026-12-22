import { type CSSProperties, useEffect, useRef, useState } from 'react';
import { api, downloadFile, errMsg } from '../api';
import type { SlideDeck, SlideItem, SlideTheme, StatusFn } from '../types';
import { Modal } from './Modal';
import { SourcePickerBar } from './SourcePickerBar';

const DEFAULT_HINT = 'Preview generated slides before downloading as PowerPoint (.pptx).';
const TABS = [
  { id: 'brief', label: '1. Brief' },
  { id: 'preview', label: '2. Preview & Download' },
];

const FALLBACK_THEME: SlideTheme = {
  id: 'clean_light', name: 'Clean Light',
  colors: { bg: '#ffffff', surface: '#f4f6fa', text: '#1c2430', muted: '#5d6b80', accent: '#2b6cb0', border: '#dce3ee', accent_text: '#ffffff' },
};

const fmtBold = (text: string) =>
  String(text || '').split(/(\*\*[^*]+\*\*)/g).map((p, i) =>
    p.startsWith('**') && p.endsWith('**') && p.length > 4 ? <strong key={i}>{p.slice(2, -2)}</strong> : p,
  );

function SlideCard({ slide, index, total, theme }: { slide: SlideItem; index: number; total: number; theme: SlideTheme }) {
  const c = theme.colors;
  const style = {
    '--sl-bg': c.bg, '--sl-surface': c.surface, '--sl-text': c.text, '--sl-muted': c.muted,
    '--sl-accent': c.accent, '--sl-border': c.border, '--sl-accent-text': c.accent_text,
  } as CSSProperties;

  let layout = slide.layout || 'bullets';
  if (layout === 'image_right' && !slide.image_url) layout = 'bullets';
  if (layout === 'table' && !slide.table?.headers?.length && !slide.table?.rows?.length) layout = 'bullets';
  const bullets = slide.bullets?.length ? slide.bullets : slide.subtitle ? [slide.subtitle] : [];

  const body = layout === 'two_column' ? (
    <div className="slide-cols">
      {[{ t: slide.left_title, b: slide.left_bullets }, { t: slide.right_title, b: slide.right_bullets }].map((col, idx) => (
        <div key={idx} className="slide-col">
          {col.t && <h5>{fmtBold(col.t)}</h5>}
          <ul>{(col.b || []).map((x, i) => <li key={i}>{fmtBold(x)}</li>)}</ul>
        </div>
      ))}
    </div>
  ) : layout === 'image_right' ? (
    <div className="slide-img-layout">
      <ul>{bullets.map((b, i) => <li key={i}>{fmtBold(b)}</li>)}</ul>
      <figure className="slide-img-box">
        <img src={slide.image_url!} alt={slide.caption || slide.heading || 'Figure'} loading="lazy" />
        {slide.caption && <figcaption>{slide.caption}</figcaption>}
      </figure>
    </div>
  ) : layout === 'table' ? (
    <div className="slide-table-wrap">
      <table className="slide-table">
        {slide.table?.headers?.length ? <thead><tr>{slide.table.headers.map((h, i) => <th key={i}>{fmtBold(h)}</th>)}</tr></thead> : null}
        {slide.table?.rows?.length ? <tbody>{slide.table.rows.map((r, ri) => <tr key={ri}>{r.map((cell, ci) => <td key={ci}>{fmtBold(cell)}</td>)}</tr>)}</tbody> : null}
      </table>
    </div>
  ) : layout === 'key_takeaways' ? (
    <div className={`slide-takeaways ${bullets.slice(0, 6).length <= 3 ? 'stack' : 'grid'}`}>
      {bullets.slice(0, 6).map((b, i) => (
        <div key={i} className="slide-takeaway-card"><span className="slide-takeaway-num">{i + 1}</span><span>{fmtBold(b)}</span></div>
      ))}
    </div>
  ) : (
    <ul className="slide-bullets">{bullets.map((b, i) => <li key={i}>{fmtBold(b)}</li>)}</ul>
  );

  return (
    <div className="slide-item">
      <div className="slide-item-head">
        <span className="muted">Slide {index + 1} / {total}</span>
        <span className="slide-layout-pill">{layout.replace(/_/g, ' ')}</span>
      </div>
      <div className={`slide-card layout-${layout}`} style={style}>
        {layout === 'title' || layout === 'section' ? (
          <div className="slide-hero">
            {layout === 'section' && <div className="slide-accent-bar" />}
            <h3>{fmtBold(slide.heading || '')}</h3>
            {slide.subtitle && <p className="slide-subtitle">{fmtBold(slide.subtitle)}</p>}
          </div>
        ) : (
          <>
            <div className="slide-card-head">
              <h4>{fmtBold(slide.heading || '')}</h4>
              {slide.subtitle && <p className="slide-subtitle-sm">{fmtBold(slide.subtitle)}</p>}
            </div>
            {body}
            <div className="slide-card-foot">{index + 1} / {total}</div>
          </>
        )}
      </div>
      {slide.speaker_notes && (
        <details className="slide-notes"><summary>Speaker notes</summary><p>{slide.speaker_notes}</p></details>
      )}
    </div>
  );
}

interface Props {
  open: boolean; onClose: () => void; allSources: string[];
  selectedPaths: string[]; selectedModel: string; status: StatusFn;
}

export function SlidesModal({ open, onClose, allSources, selectedPaths, selectedModel, status }: Props) {
  const [tab, setTab] = useState('brief');
  const [themes, setThemes] = useState<SlideTheme[]>([FALLBACK_THEME]);
  const [themesLoaded, setThemesLoaded] = useState(false);
  const [themeId, setThemeId] = useState(FALLBACK_THEME.id);
  const [language, setLanguage] = useState('English');
  const [instructions, setInstructions] = useState('');
  const [slideCount, setSlideCount] = useState('');
  const [audience, setAudience] = useState('');
  const [includeNotes, setIncludeNotes] = useState(true);
  const [modalPaths, setModalPaths] = useState<Set<string>>(new Set());
  const [pickerOpen, setPickerOpen] = useState(false);
  const [deck, setDeck] = useState<SlideDeck | null>(null);
  const [genStatus, setGenStatus] = useState({ text: DEFAULT_HINT, err: false });
  const [busy, setBusy] = useState<'gen' | 'exp' | null>(null);
  const instructionsRef = useRef<HTMLTextAreaElement | null>(null);

  useEffect(() => {
    if (!open) return;
    setModalPaths(new Set(selectedPaths));
    setPickerOpen(false);
    if (deck?.slides?.length) setTab('preview');
    else { setTab('brief'); setTimeout(() => instructionsRef.current?.focus(), 0); }

    if (!themesLoaded) {
      api<{ themes?: SlideTheme[] }>('/api/slides/themes')
        .then((res) => {
          const list = res.themes?.length ? res.themes : [FALLBACK_THEME];
          setThemes(list);
          setThemesLoaded(true);
          setThemeId((p) => (list.some((t) => t.id === p) ? p : list[0].id));
        })
        .catch(() => { setThemes([FALLBACK_THEME]); setThemesLoaded(true); });
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);

  const handleGenerate = async () => {
    const n = Number(slideCount);
    setBusy('gen');
    setGenStatus({ text: 'Generating slide deck…', err: false });
    try {
      const res = await api<{ deck?: SlideDeck; theme?: string }>('/api/slides/generate', {
        method: 'POST',
        body: {
          paths: Array.from(modalPaths), instructions: instructions.trim(), language: language || 'English',
          theme: themeId, slide_count: Number.isFinite(n) && n >= 3 ? Math.floor(n) : null,
          audience: audience.trim(), include_notes: includeNotes, model: selectedModel || null,
        },
      });
      if (res.theme) setThemeId(res.theme);
      setDeck(res.deck || null);
      setGenStatus({ text: DEFAULT_HINT, err: false });
      setTab('preview');
      status('Slide deck generated');
    } catch (e) {
      const msg = errMsg(e, 'Generation failed');
      setGenStatus({ text: msg, err: true });
      status(msg, true);
    } finally { setBusy(null); }
  };

  const handleExport = async () => {
    if (!deck?.slides?.length) { status('Generate slides first', true); return; }
    setBusy('exp');
    try { await downloadFile('/api/slides/export', { deck, theme: themeId }, 'slides.pptx'); status('Downloaded .pptx'); }
    catch (e) { status(errMsg(e, 'Export failed'), true); }
    finally { setBusy(null); }
  };

  const activeTheme = themes.find((t) => t.id === themeId) || themes[0] || FALLBACK_THEME;

  return (
    <Modal open={open} onClose={onClose} title="Create Slides" size="xl" tabs={TABS} activeTab={tab} onTabChange={setTab} bodyClassName="doc-modal-body">
      {tab === 'brief' ? (
        <div>
          <SourcePickerBar
            langId="slidesLanguage" language={language} languages={['English', 'Vietnamese']} onLanguageChange={setLanguage}
            sources={allSources.length ? allSources : selectedPaths} selected={modalPaths} onChange={setModalPaths}
            open={pickerOpen} onToggleOpen={() => setPickerOpen((v) => !v)} label="Select sources for this slide deck"
          />
          <div className="doc-prompt-wrap">
            <label htmlFor="slidesInstructions" className="doc-nlm-label">Describe the presentation you want to create</label>
            <textarea
              ref={instructionsRef} id="slidesInstructions" className="doc-prompt-box" rows={5} value={instructions}
              placeholder={'For example:\nCreate an executive pitch deck summarizing key findings, financial metrics, risks, and next steps from the selected reports.'}
              onChange={(e) => setInstructions(e.target.value)}
            />
          </div>
          <details className="settings-collapse doc-advanced">
            <summary className="settings-collapse-head">Advanced (theme, slide count &amp; options)</summary>
            <div className="settings-collapse-body doc-meta-grid">
              <label className="field-col"><span>Theme</span>
                <select value={themeId} onChange={(e) => setThemeId(e.target.value)}>
                  {themes.map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}
                </select>
              </label>
              <label className="field-col"><span>Target Slide Count</span>
                <input type="number" min={3} max={30} value={slideCount} placeholder="Auto (6-10)" onChange={(e) => setSlideCount(e.target.value)} />
              </label>
              <label className="field-col field-span-2"><span>Audience</span>
                <input type="text" value={audience} placeholder="e.g. Executive leadership, Engineering" onChange={(e) => setAudience(e.target.value)} />
              </label>
              <label className="slides-checkbox-row field-span-2">
                <input type="checkbox" checked={includeNotes} onChange={(e) => setIncludeNotes(e.target.checked)} />
                <span>Include speaker notes</span>
              </label>
            </div>
          </details>
          <div className="doc-brief-footer">
            <span className={`muted settings-note${genStatus.err ? ' doc-status-err' : ''}`}>{genStatus.text}</span>
            <button type="button" className={busy === 'gen' ? 'loading' : ''} disabled={busy === 'gen'} onClick={() => void handleGenerate()}>Generate</button>
          </div>
        </div>
      ) : (
        <div className="slides-pane-preview">
          <div className="slides-preview-toolbar">
            <span className="muted">{deck?.slides?.length ? `${deck.title || 'Slide deck'} · ${deck.slides.length} slides` : 'No slides generated yet.'}</span>
            <div className="doc-editor-actions">
              <select className="doc-pill-select" aria-label="Slide theme" value={themeId} onChange={(e) => setThemeId(e.target.value)}>
                {themes.map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}
              </select>
              <button type="button" className={`small${busy === 'exp' ? ' loading' : ''}`} disabled={busy === 'exp'} onClick={() => void handleExport()}>Download .pptx</button>
            </div>
          </div>
          <div className="slides-preview-list">
            {deck?.slides?.length
              ? deck.slides.map((s, i) => <SlideCard key={i} slide={s} index={i} total={deck.slides.length} theme={activeTheme} />)
              : <div className="muted slides-empty">Switch to the Brief tab and click Generate to create a slide deck.</div>}
          </div>
        </div>
      )}
    </Modal>
  );
}
