import type { ReactNode } from 'react';
import { X } from 'lucide-react';

interface ModalProps {
  open: boolean;
  onClose: () => void;
  title: string;
  size?: 'wide' | 'xl';
  tabs?: { id: string; label: string }[];
  activeTab?: string;
  onTabChange?: (id: string) => void;
  bodyClassName?: string;
  children: ReactNode;
}

export function Modal({
  open, onClose, title, size = 'wide', tabs, activeTab, onTabChange, bodyClassName = '', children,
}: ModalProps) {
  if (!open) return null;
  return (
    <div className="modal">
      <div className="modal-backdrop" onClick={onClose} />
      <div className={`modal-card modal-card-${size}`} role="dialog" aria-modal="true" aria-label={title}>
        <div className="modal-head">
          <h3>{title}</h3>
          <button type="button" className="modal-x" aria-label="Close" onClick={onClose}><X size={16} /></button>
        </div>
        {tabs?.length ? (
          <div className="modal-tabs" role="tablist">
            {tabs.map((t) => (
              <button
                key={t.id} type="button" role="tab" aria-selected={activeTab === t.id}
                className={`modal-tab${activeTab === t.id ? ' active' : ''}`}
                onClick={() => onTabChange?.(t.id)}
              >{t.label}</button>
            ))}
          </div>
        ) : null}
        <div className={`modal-body ${bodyClassName}`.trim()}>{children}</div>
      </div>
    </div>
  );
}
