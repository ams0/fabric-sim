// Build docs/ into a static website (GitHub Pages): node scripts/build-docs-site.mjs [OUTPUT_DIR]
// Same pages, order, anchors and links as the Docs tab (src/components/DocsView.tsx).
import { copyFileSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { load } from 'js-yaml'
import { Marked } from 'marked'

const HERE = dirname(fileURLToPath(import.meta.url))
const DOCS = resolve(HERE, '../../docs')
const OUT = resolve(process.argv[2] ?? join(HERE, '../../site'))
const REPO = 'https://github.com/ams0/fabric-sim'

const escape = (s) => s.replace(/&/g, '&amp;').replace(/"/g, '&quot;').replace(/</g, '&lt;')
const plain = (s) => escape(s.replace(/[`*]/g, ''))
const slugify = (s) => s.trim().toLowerCase().replace(/`/g, '').replace(/[^\p{L}\p{N}_\- ]/gu, '').replace(/ /g, '-')

const marked = new Marked({
  gfm: true,
  renderer: {
    heading({ tokens, depth, text }) {
      const id = escape(slugify(text))
      const anchor = depth > 1 ? `<a class="anchor" href="#${id}" aria-label="Link to this section">#</a>` : ''
      return `<h${depth} id="${id}">${this.parser.parseInline(tokens)}${anchor}</h${depth}>\n`
    },
    link({ href, tokens }) {
      const target = /^[a-z]+:/i.test(href) ? href : href.replace(/\.md(?=#|$)/, '.html')
      return `<a href="${escape(target)}">${this.parser.parseInline(tokens)}</a>`
    },
    code({ text, lang }) {
      return `<pre${lang === 'output' ? ' class="output"' : ''} tabindex="0"><code>${escape(text)}</code></pre>\n`
    },
    table(token) {
      const row = (cells, tag) => `<tr>${cells.map((c) => `<${tag}>${this.parser.parseInline(c.tokens)}</${tag}>`).join('')}</tr>`
      return `<div class="table"><table><thead>${row(token.header, 'th')}</thead><tbody>${
        token.rows.map((r) => row(r, 'td')).join('')}</tbody></table></div>\n`
    },
  },
})

function readPage(slug) {
  const markdown = readFileSync(join(DOCS, `${slug}.md`), 'utf8')
  return { slug, markdown, title: markdown.match(/^# (.+)$/m)[1] }
}

const link = (page, current) =>
  `<li><a href="${page.slug}.html"${page.slug === current ? ' aria-current="page"' : ''}>${plain(page.title)}</a></li>`

function render(page, sections, prev, next) {
  const headings = marked.lexer(page.markdown).filter((t) => t.type === 'heading' && t.depth === 2)
  const title = page.slug === 'index' ? 'fabric-sim documentation' : `${plain(page.title)} · fabric-sim`
  return `<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'self'; img-src 'self' data:">
<title>${title}</title>
<link rel="icon" href="data:,">
<link rel="stylesheet" href="docs-site.css">
<script src="docs-site.js" defer></script>
</head>
<body>
<header class="site-header">
  <a class="site-name" href="index.html">fabric-sim</a>
  <a href="book-index.html">Handbook</a>
  <a href="demo/">Demo</a>
  <a href="${REPO}">GitHub</a>
</header>
<div class="layout">
<nav class="toc" aria-label="Documentation"><details open><summary>All pages</summary>
<input type="search" placeholder="Filter pages" aria-label="Filter pages">
${sections.map((s) => `<section><h2>${escape(s.title)}</h2><ul>${s.pages.map((p) => link(p, page.slug)).join('')}</ul></section>`).join('\n')}
</details></nav>
<main>
<article>
${marked.parse(page.markdown)}</article>
<nav class="pager" aria-label="Previous and next page">
${prev ? `<a href="${prev.slug}.html"><small>Previous</small>${plain(prev.title)}</a>` : ''}
${next ? `<a href="${next.slug}.html"><small>Next</small>${plain(next.title)}</a>` : ''}
</nav>
</main>
${headings.length > 2 ? `<aside class="on-page" aria-label="On this page"><h2>On this page</h2><ul>${
    headings.map((h) => `<li><a href="#${escape(slugify(h.text))}">${plain(h.text)}</a></li>`).join('')}</ul></aside>` : ''}
</div>
</body>
</html>
`
}

const toc = load(readFileSync(join(DOCS, 'toc.yaml'), 'utf8'))
const sections = toc.sections.map((s) => ({ title: s.title, pages: s.pages.map(readPage) }))
const pages = sections.flatMap((s) => s.pages)
mkdirSync(OUT, { recursive: true })
pages.forEach((p, i) => writeFileSync(join(OUT, `${p.slug}.html`), render(p, sections, pages[i - 1], pages[i + 1])))
for (const asset of ['docs-site.css', 'docs-site.js']) copyFileSync(join(HERE, asset), join(OUT, asset))
console.log(`${pages.length} pages in ${OUT}`)
