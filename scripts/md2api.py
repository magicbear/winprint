"""把 winprint-web/API.md 转成自包含的 web/api.html（零依赖，无 CDN）。"""
import html
import re
import sys
from pathlib import Path

SRC = Path(sys.argv[1])
DST = Path(sys.argv[2])

lines = SRC.read_text(encoding="utf-8").splitlines()


def slug(text):
    text = re.sub(r"[`*]", "", text).strip().lower()
    text = re.sub(r"[^\w\u4e00-\u9fff]+", "-", text).strip("-")
    return text or "section"


def inline(text):
    # 表格里的行内代码常写成 `` `x` `` 以避开竖线；渲染时折叠成单反引号
    text = re.sub(r"`{2,}([^`]+)`{2,}", r"`\1`", text)
    # 孤立的 ** 会把文本割成多行，去掉以免 HTML 里露出字面星号
    if text.count("**") % 2:
        text = text.replace("**", "")
    out = []
    pos = 0
    for m in re.finditer(r"`([^`]+)`|\*\*([^*]+)\*\*|\[([^\]]+)\]\(([^)]+)\)", text):
        out.append(html.escape(text[pos:m.start()]))
        if m.group(1) is not None:
            out.append(f"<code>{html.escape(m.group(1))}</code>")
        elif m.group(2) is not None:
            out.append(f"<strong>{html.escape(m.group(2))}</strong>")
        else:
            label, href = m.group(3), m.group(4)
            if href.startswith("http"):
                out.append(f'<a href="{html.escape(href)}" target="_blank" rel="noopener">{html.escape(label)}</a>')
            else:
                out.append(html.escape(label))
        pos = m.end()
    out.append(html.escape(text[pos:]))
    return "".join(out)


def bt_escape(text):
    """目录条目里裸露的反引号转成 HTML 实体，保持单行字符串。"""
    return text.replace("`", "&#96;")


def split_row(line):
    line = line.strip()
    if line.startswith("|"):
        line = line[1:]
    if line.endswith("|") and not line.endswith("\\|"):
        line = line[:-1]
    cells, buf, pos = [], [], 0
    while pos < len(line):
        ch = line[pos]
        if ch == "\\" and pos + 1 < len(line) and line[pos + 1] == "|":
            buf.append("|")
            pos += 2
            continue
        if ch == "|":
            cells.append("".join(buf).strip())
            buf = []
        else:
            buf.append(ch)
        pos += 1
    cells.append("".join(buf).strip())
    return cells


toc = []
body = []
i = 0
first_h1 = None
while i < len(lines):
    line = lines[i]
    if line.startswith("```"):
        lang = line[3:].strip() or "text"
        i += 1
        code = []
        while i < len(lines) and not lines[i].startswith("```"):
            code.append(lines[i])
            i += 1
        i += 1
        body.append(
            '<div class="code"><div class="code-bar"><span class="lang">%s</span>'
            '<button class="copy" type="button">复制</button></div>'
            '<pre><code class="language-%s">%s</code></pre></div>'
            % (html.escape(lang), html.escape(lang), html.escape("\n".join(code)))
        )
        continue
    m = re.match(r"^(#{1,4})\s+(.*)$", line)
    if m:
        level = len(m.group(1))
        title = m.group(2).strip()
        sid = slug(title)
        if level == 1 and first_h1 is None:
            first_h1 = (sid, title)
        if 2 <= level <= 3:
            toc.append((level, sid, title))
        shown = title
        if level == 1:
            shown = re.sub(r"\s*（[^（）]*）\s*$", "", title)
        body.append(f'<h{level} id="{sid}">{inline(shown)}</h{level}>')
        i += 1
        continue
    if line.strip() == "---":
        i += 1
        continue
    if line.startswith("|"):
        rows = []
        while i < len(lines) and lines[i].startswith("|"):
            rows.append(split_row(lines[i]))
            i += 1
        header = rows[0]
        data = [r for r in rows[1:] if not all(re.fullmatch(r":?-{2,}:?", c) for c in r if c)]
        out = ['<div class="table-wrap"><table><thead><tr>']
        out += [f"<th>{inline(c)}</th>" for c in header]
        out.append("</tr></thead><tbody>")
        for r in data:
            r = r + [""] * (len(header) - len(r))
            out.append("<tr>" + "".join(f"<td>{inline(c)}</td>" for c in r) + "</tr>")
        out.append("</tbody></table></div>")
        body.append("".join(out))
        continue
    m = re.match(r"^(\s*)[-*]\s+(.*)$", line)
    if m:
        items = []
        while i < len(lines) and (mm := re.match(r"^\s*[-*]\s+(.*)$", lines[i])):
            items.append(f"<li>{inline(mm.group(1))}</li>")
            i += 1
        body.append("<ul>" + "".join(items) + "</ul>")
        continue
    m = re.match(r"^(\d+)\.\s+(.*)$", line)
    if m:
        items = []
        while i < len(lines) and (mm := re.match(r"^\s*\d+\.\s+(.*)$", lines[i])):
            items.append(f"<li>{inline(mm.group(1))}</li>")
            i += 1
        body.append("<ol>" + "".join(items) + "</ol>")
        continue
    if line.startswith(">"):
        quote = []
        while i < len(lines) and lines[i].startswith(">"):
            quote.append(inline(lines[i].lstrip(">").strip()))
            i += 1
        body.append("<blockquote>" + "<br>".join(quote) + "</blockquote>")
        continue
    if not line.strip():
        i += 1
        continue
    para = [line]
    i += 1
    while i < len(lines) and lines[i].strip() and not re.match(r"^(#{1,4}\s|```|\||\s*[-*]\s|\s*\d+\.\s|>)", lines[i]):
        para.append(lines[i])
        i += 1
    body.append("<p>" + "<br>".join(inline(p) for p in para) + "</p>")

toc_html = "".join(
    f'<a class="toc-l{level}" href="#{sid}">{inline(title).replace("`", "&#96;")}</a>' for level, sid, title in toc
)
title = first_h1[1] if first_h1 else "WinPrint API"

css = """
:root { --mono: ui-monospace, "SFMono-Regular", "Cascadia Code", Menlo, Consolas, monospace; --code-bg: var(--surface-2); --accent-bar: var(--primary); }
* { box-sizing: border-box; }
html { scroll-behavior: smooth; scroll-padding-top: 24px; }
body { margin: 0; background: var(--bg); color: var(--text); font-family: var(--font-sans); font-size: var(--text-base); line-height: var(--leading-normal); -webkit-font-smoothing: antialiased; }
.topbar { position: sticky; top: 0; z-index: 10; display: flex; align-items: center; justify-content: space-between; gap: var(--space-3); height: var(--header-height); padding: 0 var(--space-5); background: var(--surface-glass); -webkit-backdrop-filter: blur(12px); backdrop-filter: blur(12px); border-bottom: 1px solid var(--border); }
.topbar .brand { display: flex; align-items: center; gap: var(--space-2); font-weight: var(--weight-bold); font-size: var(--text-md); }
.topbar .brand svg { width: 22px; height: 22px; color: var(--primary); }
.topbar nav { display: flex; gap: var(--space-2); }
.topbar nav a { color: var(--text-secondary); text-decoration: none; font-size: var(--text-sm); font-weight: var(--weight-medium); padding: 6px 10px; border-radius: var(--radius-sm); border: 1px solid var(--border); transition: background-color var(--duration-fast) var(--ease-out); }
.topbar nav a:hover { background: var(--surface-hover); color: var(--text); }
.layout { display: grid; grid-template-columns: 280px minmax(0, 1fr); gap: var(--space-6); max-width: var(--container-max); margin: 0 auto; padding: var(--space-6) var(--space-5) var(--space-10); }
.sidebar { position: sticky; top: calc(var(--header-height) + var(--space-4)); align-self: start; max-height: calc(100dvh - var(--header-height) - var(--space-8)); overflow-y: auto; padding: var(--space-3) var(--space-2); border: 1px solid var(--border); border-radius: var(--radius-lg); background: var(--surface); box-shadow: var(--card-shadow); }
.sidebar .toc-title { font-size: var(--text-xs); text-transform: uppercase; letter-spacing: .06em; color: var(--text-muted); padding: 0 var(--space-2) var(--space-2); }
.sidebar a { display: block; padding: 5px var(--space-2); border-radius: var(--radius-xs); color: var(--text-secondary); text-decoration: none; font-size: var(--text-sm); border-left: 2px solid transparent; }
.sidebar a:hover { background: var(--surface-hover); color: var(--text); }
.sidebar a code { overflow-wrap: anywhere; word-break: break-word; }
.sidebar a.toc-l3 { padding-left: var(--space-4); font-size: var(--text-xs); color: var(--text-muted); }
.content { min-width: 0; background: var(--surface); border: 1px solid var(--border); border-radius: var(--radius-lg); box-shadow: var(--card-shadow); padding: var(--space-6) var(--space-8); }
.content h1 { font-size: 26px; line-height: var(--leading-tight); margin: 0 0 var(--space-4); letter-spacing: -.01em; }
.content h2 { font-size: var(--text-xl); margin: var(--space-10) 0 var(--space-3); padding-top: var(--space-2); border-top: 1px solid var(--border-subtle); }
.content h2:first-of-type { margin-top: var(--space-6); }
.content h3 { font-size: var(--text-lg); margin: var(--space-6) 0 var(--space-2); }
.content h4 { font-size: var(--text-md); margin: var(--space-5) 0 var(--space-2); }
.content p { margin: 0 0 var(--space-3); color: var(--text-secondary); }
.content a { color: var(--primary); }
.content ul, .content ol { margin: 0 0 var(--space-3); padding-left: 1.4em; color: var(--text-secondary); }
.content li { margin: 2px 0; }
.content code { font-family: var(--mono); font-size: .92em; background: var(--surface-3); border: 1px solid var(--border-subtle); border-radius: var(--radius-xs); padding: 1px 5px; color: var(--text); }
.content blockquote { margin: 0 0 var(--space-3); padding: var(--space-2) var(--space-3); border-left: 3px solid var(--primary); background: var(--primary-soft); border-radius: var(--radius-sm); color: var(--text-secondary); font-size: var(--text-sm); }
.table-wrap { overflow-x: auto; margin: 0 0 var(--space-4); border: 1px solid var(--border); border-radius: var(--radius-md); }
table { width: 100%; border-collapse: collapse; font-size: var(--text-sm); }
th, td { text-align: left; padding: var(--space-2) var(--space-3); border-bottom: 1px solid var(--border-subtle); vertical-align: top; }
th { background: var(--surface-2); font-weight: var(--weight-semibold); color: var(--text); white-space: nowrap; }
td { color: var(--text-secondary); }
tr:last-child td { border-bottom: 0; }
td code { white-space: nowrap; }
.code { position: relative; margin: 0 0 var(--space-4); border: 1px solid var(--border); border-radius: var(--radius-md); overflow: hidden; background: var(--code-bg); }
.code-bar { display: flex; align-items: center; justify-content: space-between; padding: 4px var(--space-2) 4px var(--space-3); border-bottom: 1px solid var(--border-subtle); background: var(--surface-3); }
.code-bar .lang { font-family: var(--mono); font-size: 11px; color: var(--text-muted); text-transform: uppercase; letter-spacing: .04em; }
.code-bar .copy { font: inherit; font-size: var(--text-xs); font-weight: var(--weight-semibold); color: var(--text-secondary); background: var(--surface); border: 1px solid var(--border); border-radius: var(--radius-xs); padding: 2px 8px; cursor: pointer; transition: background-color var(--duration-fast) var(--ease-out); }
.code-bar .copy:hover { background: var(--surface-hover); color: var(--text); }
.code-bar .copy.done { color: var(--success); border-color: var(--success-border); background: var(--success-soft); }
.code pre { margin: 0; padding: var(--space-3); overflow-x: auto; }
.code pre code { background: none; border: 0; padding: 0; font-size: 12.5px; line-height: 1.55; color: var(--text); display: block; }
@media (max-width: 900px) {
  .layout { grid-template-columns: 1fr; padding: var(--space-4) var(--space-3) var(--space-8); gap: var(--space-4); }
  .sidebar { position: static; max-height: none; }
  .content { padding: var(--space-4); }
  .topbar { padding: 0 var(--space-3); }
}
"""

js = """
document.addEventListener('click', (event) => {
  const btn = event.target.closest('.copy');
  if (!btn) return;
  const code = btn.closest('.code').querySelector('code');
  const text = code ? code.innerText : '';
  const done = () => {
    btn.textContent = '已复制';
    btn.classList.add('done');
    setTimeout(() => { btn.textContent = '复制'; btn.classList.remove('done'); }, 1500);
  };
  if (navigator.clipboard && window.isSecureContext) {
    navigator.clipboard.writeText(text).then(done).catch(() => fallback(text, done));
  } else {
    fallback(text, done);
  }
});
function fallback(text, done) {
  const ta = document.createElement('textarea');
  ta.value = text;
  ta.setAttribute('readonly', '');
  ta.style.position = 'fixed';
  ta.style.opacity = '0';
  document.body.appendChild(ta);
  ta.select();
  try { document.execCommand('copy'); done(); } catch (e) { /* 忽略 */ }
  document.body.removeChild(ta);
}
// 示例里的占位主机替换为实际访问的主机，文档在任意部署地址下都能"复制即用"。
(() => {
  const placeholder = 'printer.local:8000';
  const host = location.host;
  if (!host || host === placeholder) return;
  for (const node of document.querySelectorAll('code, .content p, .content td, .content li, .content blockquote')) {
    const walker = document.createTreeWalker(node, NodeFilter.SHOW_TEXT);
    const texts = [];
    while (walker.nextNode()) texts.push(walker.currentNode);
    for (const text of texts) {
      if (text.nodeValue.includes(placeholder)) text.nodeValue = text.nodeValue.split(placeholder).join(host);
    }
  }
  for (const link of document.querySelectorAll('.content a')) {
    if (link.href.includes(placeholder)) link.href = link.href.split(placeholder).join(host);
  }
})();
const links = [...document.querySelectorAll('.sidebar a')];
const heads = links.map((a) => document.getElementById(a.hash.slice(1))).filter(Boolean);
if ('IntersectionObserver' in window) {
  const io = new IntersectionObserver((entries) => {
    for (const entry of entries) {
      if (!entry.isIntersecting) continue;
      links.forEach((a) => a.classList.toggle('active', a.hash === '#' + entry.target.id));
    }
  }, { rootMargin: '0px 0px -70% 0px' });
  heads.forEach((h) => io.observe(h));
}
"""

doc = f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover" />
<meta name="color-scheme" content="light dark" />
<meta name="apple-mobile-web-app-capable" content="yes" />
<meta name="apple-mobile-web-app-status-bar-style" content="default" />
<meta name="apple-mobile-web-app-title" content="WinPrint" />
<meta name="theme-color" content="#f1f4f8" media="(prefers-color-scheme: light)" />
<meta name="theme-color" content="#0c1017" media="(prefers-color-scheme: dark)" />
<title>{html.escape(title)} — WinPrint API</title>
<link rel="icon" type="image/svg+xml" href="./favicon.svg" />
<link rel="apple-touch-icon" href="./apple-touch-icon.png" />
<link rel="manifest" href="./manifest.webmanifest" />
<link rel="stylesheet" href="./theme.css" />
<style>{css}</style>
<link rel="stylesheet" href="./nav.css" />
</head>
<body>
<header class="topbar">
  <div class="brand">
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="6 9 6 2 18 2 18 9"/><path d="M6 18H4a2 2 0 0 1-2-2v-5a2 2 0 0 1 2-2h16a2 2 0 0 1 2 2v5a2 2 0 0 1-2 2h-2"/><rect x="6" y="14" width="12" height="8"/></svg>
    <span>{html.escape(title)}</span>
  </div>
  <nav>
    <a href="./">返回 Web 界面</a>
    <a href="/openapi.json" target="_blank" rel="noopener">/openapi.json</a>
  </nav>
</header>
<div class="layout">
  <nav class="sidebar" aria-label="目录">
    <div class="toc-title">目录</div>
    {toc_html}
  </nav>
  <main class="content">
    {''.join(body)}
  </main>
</div>
<div id="appNav"></div>
<script type="module" src="./nav.js"></script>
<script>{js}</script>
</body>
</html>
"""
DST.write_text(doc, encoding="utf-8")
print(f"{DST} <- {SRC} ({len(doc)} bytes, {len(toc)} toc entries)")