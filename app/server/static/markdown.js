export function escapeHtml(s) {
  return String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}

export function inlineMd(s) {
  const spans = [];
  let out = escapeHtml(s).replace(/`([^`]+)`/g, (_, code) => {
    spans.push(`<code class="inline">${code}</code>`);
    return `\u0000CODE${spans.length - 1}\u0000`;
  });
  out = out
    .replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>')
    .replace(/__([^_]+)__/g, '<strong>$1</strong>')
    .replace(/(^|[^*])\*([^*\n]+)\*/g, '$1<em>$2</em>')
    .replace(/(^|[^_\w])_([^_\n]+)_/g, '$1<em>$2</em>')
    .replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noopener">$1</a>');
  return out.replace(/\u0000CODE(\d+)\u0000/g, (_, idx) => spans[Number(idx)] || '');
}

export function renderMarkdown(src) {
  if (!src) return '';
  const lines = String(src).replace(/\r\n?/g, '\n').split('\n');
  const out = [];
  const isBlockStart = (l) =>
    /^```|^#{1,6}\s|^>\s?|^\s*[-*+]\s+|^\s*\d+[.)]\s+|^\s*([-*_])\1{2,}\s*$|^!\[[^\]]*\]\(\/api\/documents\/image\/[0-9a-f]{32}_[A-Za-z0-9.-]+_p\d+\)$/.test(l);

  for (let i = 0; i < lines.length; ) {
    const line = lines[i];
    const fence = line.match(/^```(.*)$/);
    if (fence) {
      const buf = [];
      for (i++; i < lines.length && !/^```/.test(lines[i]); i++) buf.push(lines[i]);
      i++;
      const lang = fence[1].trim();
      out.push(`<pre class="code"><code${lang ? ` data-lang="${escapeHtml(lang)}"` : ''}>${escapeHtml(buf.join('\n'))}</code></pre>`);
      continue;
    }
    if (!line.trim()) { i++; continue; }

    const h = line.match(/^(#{1,6})\s+(.*)$/);
    if (h) { out.push(`<h${h[1].length}>${inlineMd(h[2])}</h${h[1].length}>`); i++; continue; }
    const img = line.trim().match(/^!\[([^\]]*)\]\((\/api\/documents\/image\/[0-9a-f]{32}_[A-Za-z0-9.-]+_p\d+)\)$/);
    if (img) {
      const alt = escapeHtml(img[1].trim());
      const srcUrl = escapeHtml(img[2]);
      out.push(`<figure class="md-figure"><img src="${srcUrl}" alt="${alt}" loading="lazy">${alt ? `<figcaption>${alt}</figcaption>` : ''}</figure>`);
      i++;
      continue;
    }
    if (/^\s*([-*_])\1{2,}\s*$/.test(line)) { out.push('<hr>'); i++; continue; }

    if (/^>\s?/.test(line)) {
      const buf = [];
      while (i < lines.length && /^>\s?/.test(lines[i])) buf.push(lines[i++].replace(/^>\s?/, ''));
      out.push(`<blockquote>${renderMarkdown(buf.join('\n'))}</blockquote>`);
      continue;
    }

    if (line.includes('|') && i + 1 < lines.length && lines[i + 1].includes('-') && /^\s*\|?[\s:|-]+\|[\s:|-]*$/.test(lines[i + 1])) {
      const cells = (l) => l.trim().replace(/^\||\|$/g, '').split('|').map((c) => c.trim());
      const head = cells(line);
      const rows = [];
      for (i += 2; i < lines.length && lines[i].includes('|'); i++) rows.push(cells(lines[i]));
      out.push(
        `<table><thead><tr>${head.map((c) => `<th>${inlineMd(c)}</th>`).join('')}</tr></thead><tbody>` +
        rows.map((r) => `<tr>${r.map((c) => `<td>${inlineMd(c)}</td>`).join('')}</tr>`).join('') +
        '</tbody></table>',
      );
      continue;
    }

    const ul = /^\s*[-*+]\s+/.test(line);
    const ol = /^\s*\d+[.)]\s+/.test(line);
    if (ul || ol) {
      const re = ul ? /^\s*[-*+]\s+/ : /^\s*\d+[.)]\s+/;
      const tag = ul ? 'ul' : 'ol';
      const buf = [];
      while (i < lines.length && re.test(lines[i])) buf.push(lines[i++].replace(re, ''));
      out.push(`<${tag}>${buf.map((x) => `<li>${inlineMd(x)}</li>`).join('')}</${tag}>`);
      continue;
    }

    const buf = [lines[i++]];
    while (i < lines.length && lines[i].trim() && !isBlockStart(lines[i])) buf.push(lines[i++]);
    out.push(`<p>${inlineMd(buf.join('\n')).replace(/\n/g, '<br>')}</p>`);
  }
  return out.join('\n');
}

export function sourcesHtml(sources, externalSources = []) {
  const blocks = [];
  const local = (sources || []).map((s, i) => {
    const label = s.title || s.path || 'source';
    const hasPage = typeof s.page === 'number' && s.page > 0;
    const page = hasPage ? ` · p. ${s.page}` : '';
    const sec = s.section_title_clean || s.section_heading;
    const score = typeof s.score === 'number' ? ` · ${s.score.toFixed(3)}` : '';
    const text = `<b>[${i + 1}]</b> ${escapeHtml(label)}${page}${sec ? ' · ' + escapeHtml(sec) : ''}${score}`;
    if (s.path) {
      return `<button type="button" class="src src-link" data-path="${escapeHtml(s.path)}"${hasPage ? ` data-page="${s.page}"` : ''} title="Open in viewer">${text}</button>`;
    }
    return `<span class="src">${text}</span>`;
  }).join('');
  if (local) blocks.push(`<div class="muted" style="margin-bottom:4px">Sources</div>${local}`);

  const web = (externalSources || []).map((s) => {
    const title = s.title || s.url || 'web result';
    const isHttp = typeof s.url === 'string' && /^https?:\/\//i.test(s.url);
    const link = isHttp ? `<a href="${escapeHtml(s.url)}" target="_blank" rel="noopener noreferrer">${escapeHtml(title)}</a>` : `<span>${escapeHtml(title)}</span>`;
    const snippet = s.snippet ? `<div class="muted">${escapeHtml(s.snippet.slice(0, 160))}</div>` : '';
    return `<div class="src web">${link}${snippet}</div>`;
  }).join('');
  if (web) blocks.push(`<div class="muted" style="margin:6px 0 4px">Web sources</div>${web}`);

  if (!blocks.length) return '';
  const count = (sources || []).length + (externalSources || []).length;
  return `<details class="sources"><summary>Sources (${count})</summary><div class="sources-body">${blocks.join('')}</div></details>`;
}
