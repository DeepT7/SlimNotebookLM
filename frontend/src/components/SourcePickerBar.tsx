import { baseName } from '../api';

interface SourcePickerBarProps {
  langId: string;
  language: string;
  languages: string[];
  onLanguageChange: (val: string) => void;
  sources: string[];
  selected: Set<string>;
  onChange: (next: Set<string>) => void;
  open: boolean;
  onToggleOpen: () => void;
  label: string;
}

export function SourcePickerBar({
  langId, language, languages, onLanguageChange, sources, selected, onChange, open, onToggleOpen, label,
}: SourcePickerBarProps) {
  return (
    <>
      <div className="doc-nlm-bar">
        <div className="doc-nlm-col">
          <label htmlFor={langId} className="doc-nlm-label">Choose language</label>
          <select id={langId} className="doc-pill-select" value={language} onChange={(e) => onLanguageChange(e.target.value)}>
            {languages.map((l) => <option key={l} value={l}>{l}</option>)}
          </select>
        </div>
        <div className="doc-nlm-col">
          <span className="doc-nlm-label">Sources</span>
          <button type="button" className="doc-pill-btn" aria-expanded={open} onClick={onToggleOpen}>
            <span>{selected.size} {selected.size === 1 ? 'source' : 'sources'}</span>
            <span aria-hidden="true">›</span>
          </button>
        </div>
      </div>
      {open && (
        <div className="doc-sources-picker">
          <div className="doc-sources-picker-head">
            <span className="muted">{label}</span>
            <div className="doc-sources-picker-actions">
              <button type="button" className="ghost small" onClick={() => onChange(new Set(sources))}>All</button>
              <button type="button" className="ghost small" onClick={() => onChange(new Set())}>None</button>
            </div>
          </div>
          <div className="doc-sources-list">
            {sources.length ? sources.map((p) => (
              <label key={p} className="doc-src-row">
                <input
                  type="checkbox"
                  checked={selected.has(p)}
                  onChange={(e) => {
                    const next = new Set(selected);
                    e.target.checked ? next.add(p) : next.delete(p);
                    onChange(next);
                  }}
                />
                <span title={p}>{baseName(p)}</span>
              </label>
            )) : <div className="muted">No indexed sources available.</div>}
          </div>
        </div>
      )}
    </>
  );
}
