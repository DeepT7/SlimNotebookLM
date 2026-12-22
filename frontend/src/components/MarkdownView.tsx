import { type ReactNode, isValidElement, useMemo, useRef, useState } from 'react';
import ReactMarkdown, { type Components } from 'react-markdown';
import remarkGfm from 'remark-gfm';
import remarkMath from 'remark-math';
import rehypeKatex from 'rehype-katex';
import rehypeHighlight from 'rehype-highlight';
import { Check, Copy } from 'lucide-react';
import { copyTextToClipboard } from '../api';
import type { SourceRef } from '../types';

interface Props {
  content: string;
  sources?: SourceRef[];
  onOpenSource?: (path: string, page?: number) => void;
  className?: string;
}

const preprocessCitations = (md: string, count: number): string =>
  md.split(/(```[\s\S]*?```)/g).map((part, i) =>
    i % 2 === 1 ? part : part.split(/(`[^`\n]+`)/g).map((seg, j) =>
      j % 2 === 1 ? seg : seg.replace(/\[(\d+)\](?!\()/g, (m, n) => (+n >= 1 && +n <= count ? `[${n}](#cite-${n})` : m)),
    ).join(''),
  ).join('');

const extractText = (node: ReactNode): string =>
  node == null || typeof node === 'boolean' ? ''
    : typeof node === 'string' || typeof node === 'number' ? String(node)
      : Array.isArray(node) ? node.map(extractText).join('')
        : isValidElement<{ children?: ReactNode }>(node) ? extractText(node.props.children) : '';

function CodeBlock({ children }: { children?: ReactNode }) {
  const [copied, setCopied] = useState(false);
  const timer = useRef<number | null>(null);
  const lang = isValidElement<{ className?: string }>(children)
    ? (children.props.className || '').match(/language-([A-Za-z0-9_+-]+)/)?.[1] || 'text'
    : 'text';

  const onCopy = async () => {
    if (!(await copyTextToClipboard(extractText(children).replace(/\n$/, '')))) return;
    if (timer.current) window.clearTimeout(timer.current);
    setCopied(true);
    timer.current = window.setTimeout(() => setCopied(false), 1600);
  };

  return (
    <div className="md-code-block">
      <div className="md-code-head">
        <span className="md-code-lang">{lang}</span>
        <button type="button" className={`md-code-copy${copied ? ' copied' : ''}`} onClick={onCopy} aria-label={copied ? 'Copied' : 'Copy code'}>
          {copied ? <Check size={13} /> : <Copy size={13} />}
          <span>{copied ? 'Copied' : 'Copy'}</span>
        </button>
      </div>
      <pre className="code">{children}</pre>
    </div>
  );
}

export function MarkdownView({ content, sources, onOpenSource, className = '' }: Props) {
  const processed = useMemo(
    () => (sources?.length && onOpenSource ? preprocessCitations(content, sources.length) : content),
    [content, sources, onOpenSource],
  );

  const components = useMemo<Components>(() => ({
    pre: ({ children }) => <CodeBlock>{children}</CodeBlock>,
    code: ({ className: cls, children, ...props }) =>
      cls && /language-|hljs/.test(cls)
        ? <code className={cls} {...props}>{children}</code>
        : <code className="inline" {...props}>{children}</code>,
    a: ({ href, children, ...props }) => {
      const m = typeof href === 'string' ? href.match(/^#cite-(\d+)$/) : null;
      const src = m && sources ? sources[+m[1] - 1] : undefined;
      if (m && src && onOpenSource) {
        const hasPage = typeof src.page === 'number' && src.page > 0;
        const tip = `${src.title || src.path || `Source ${m[1]}`}${hasPage ? ` · p. ${src.page}` : ''}`;
        return (
          <button
            type="button" className="cite-pill" title={tip} disabled={!src.path}
            aria-label={`Open source ${m[1]}: ${tip}`}
            onClick={() => src.path && onOpenSource(src.path, hasPage ? src.page : undefined)}
          >{m[1]}</button>
        );
      }
      return <a href={href} target="_blank" rel="noopener noreferrer" {...props}>{children}</a>;
    },
    img: ({ src, alt }) => {
      const url = typeof src === 'string' ? src : '';
      return url.startsWith('/api/documents/image/')
        ? <figure className="md-figure"><img src={url} alt={alt || ''} loading="lazy" />{alt && <figcaption>{alt}</figcaption>}</figure>
        : <img src={url} alt={alt || ''} loading="lazy" />;
    },
  }), [sources, onOpenSource]);

  if (!content) return null;
  return (
    <div className={`md ${className}`.trim()}>
      <ReactMarkdown remarkPlugins={[remarkGfm, remarkMath]} rehypePlugins={[rehypeKatex, [rehypeHighlight, { detect: true, ignoreMissing: true }]]} components={components}>
        {processed}
      </ReactMarkdown>
    </div>
  );
}
