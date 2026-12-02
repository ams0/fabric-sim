import { useEffect, useMemo, useRef, useState } from 'react'
import { Marked, type Tokens } from 'marked'
import DOMPurify from 'dompurify'
import { ArrowLeft, ArrowRight, BookOpen, Search } from 'lucide-react'
import { api } from '../api'
import type { DocsToc } from '../types'

/** GitHub-style heading anchors; tests/test_docs.py uses the same rule. */
export function slugify(text: string): string {
  return text.trim().toLowerCase().replace(/`/g, '').replace(/[^\p{L}\p{N}_\- ]/gu, '').replace(/ /g, '-')
}

export function docHref(slug: string, anchor?: string): string {
  return `#/docs/${slug}${anchor ? `/${anchor}` : ''}`
}

function escapeAttr(s: string): string {
  return s.replace(/&/g, '&amp;').replace(/"/g, '&quot;').replace(/</g, '&lt;')
}

function makeRenderer(current: string) {
  return new Marked({
    gfm: true,
    renderer: {
      heading(this: { parser: { parseInline: (t: Tokens.Generic[]) => string } }, { tokens, depth, text }: Tokens.Heading) {
        const id = slugify(text)
        const inner = this.parser.parseInline(tokens)
        const link = depth > 1 ? `<a class="doc-anchor" href="${docHref(current, id)}" aria-label="Link to this section">#</a>` : ''
        return `<h${depth} id="${escapeAttr(id)}">${inner}${link}</h${depth}>\n`
      },
      link(this: { parser: { parseInline: (t: Tokens.Generic[]) => string } }, { href, title, tokens }: Tokens.Link) {
        const inner = this.parser.parseInline(tokens)
        const t = title ? ` title="${escapeAttr(title)}"` : ''
        if (/^[a-z]+:\/\//i.test(href) || href.startsWith('mailto:')) {
          return `<a href="${escapeAttr(href)}"${t} target="_blank" rel="noopener noreferrer">${inner}</a>`
        }
        if (href.startsWith('/')) return `<a href="${escapeAttr(href)}"${t} target="_blank" rel="noopener noreferrer">${inner}</a>`
        const [page, anchor] = href.split('#')
        const slug = page ? page.replace(/\.md$/, '') : current
        return `<a href="${escapeAttr(docHref(slug, anchor))}"${t}>${inner}</a>`
      },
    },
  })
}

export function DocsView({ slug, anchor, onError }: { slug: string; anchor?: string; onError: (m: string) => void }) {
  const [toc, setToc] = useState<DocsToc | null>(null)
  const [page, setPage] = useState<{ slug: string; title: string; html: string; headings: { id: string; text: string }[] } | null>(null)
  const [missing, setMissing] = useState(false)
  const [query, setQuery] = useState('')
  const articleRef = useRef<HTMLElement>(null)

  useEffect(() => {
    api.docsToc().then(setToc).catch((e) => onError((e as Error).message))
  }, [onError])

  useEffect(() => {
    let cancelled = false
    setMissing(false)
    api.docsPage(slug)
      .then((p) => {
        if (cancelled) return
        const md = makeRenderer(slug)
        const tokens = md.lexer(p.markdown)
        const headings = tokens
          .filter((t): t is Tokens.Heading => t.type === 'heading' && (t as Tokens.Heading).depth === 2)
          .map((t) => ({ id: slugify(t.text), text: t.text.replace(/`/g, '') }))
        const html = DOMPurify.sanitize(md.parser(tokens), { ADD_ATTR: ['target'] })
        setPage({ slug, title: p.title, html, headings })
        document.title = `${p.title} · fabric-sim docs`
      })
      .catch(() => { if (!cancelled) { setPage(null); setMissing(true) } })
    return () => { cancelled = true }
  }, [slug])

  useEffect(() => {
    if (!page) return
    if (anchor) document.getElementById(anchor)?.scrollIntoView({ block: 'start' })
    else articleRef.current?.closest('.docs-main')?.scrollTo({ top: 0 })
  }, [page, anchor])

  useEffect(() => () => { document.title = 'fabric-sim' }, [])

  const flat = useMemo(() => (toc?.sections ?? []).flatMap((s) => s.pages), [toc])
  const idx = flat.findIndex((p) => p.slug === slug)
  const prev = idx > 0 ? flat[idx - 1] : null
  const next = idx >= 0 && idx < flat.length - 1 ? flat[idx + 1] : null
  const q = query.trim().toLowerCase()

  if (toc && !toc.available) {
    return (
      <div className="docs">
        <div className="empty-state docs-empty">
          <BookOpen size={22} />
          <p>The documentation folder was not found. It ships in the container image and in the repository's
            <code> docs/</code> folder; set <code>FABRIC_SIM_DOCS</code> to point at it.</p>
        </div>
      </div>
    )
  }

  return (
    <div className="docs">
      <nav className="docs-toc" aria-label="Documentation">
        <label className="search docs-search">
          <Search size={14} />
          <input placeholder="Filter pages" value={query} onChange={(e) => setQuery(e.target.value)} />
        </label>
        {(toc?.sections ?? []).map((s) => {
          const pages = s.pages.filter((p) => !q || p.title.toLowerCase().includes(q) || p.slug.includes(q))
          if (!pages.length) return null
          return (
            <div key={s.title} className="docs-toc-section">
              <div className="docs-toc-title">{s.title}</div>
              {pages.map((p) => (
                <a key={p.slug} href={docHref(p.slug)} className={`docs-toc-item ${p.slug === slug ? 'active' : ''}`}
                   aria-current={p.slug === slug ? 'page' : undefined}>{p.title}</a>
              ))}
            </div>
          )
        })}
      </nav>
      <div className="docs-main">
        {missing && (
          <div className="empty-state docs-empty">
            <p>No page called <code>{slug}</code>. <a href={docHref('index')}>Back to the overview</a>.</p>
          </div>
        )}
        {page && (
          <>
            <article ref={articleRef} className="doc" dangerouslySetInnerHTML={{ __html: page.html }} />
            <div className="doc-pager">
              {prev ? <a href={docHref(prev.slug)} className="doc-pager-link"><ArrowLeft size={15} /><span><small>Previous</small>{prev.title}</span></a> : <span />}
              {next ? <a href={docHref(next.slug)} className="doc-pager-link next"><span><small>Next</small>{next.title}</span><ArrowRight size={15} /></a> : <span />}
            </div>
          </>
        )}
      </div>
      {page && page.headings.length > 2 && (
        <aside className="docs-onpage" aria-label="On this page">
          <div className="docs-toc-title">On this page</div>
          {page.headings.map((h) => (
            <a key={h.id} href={docHref(slug, h.id)} className={`docs-onpage-item ${h.id === anchor ? 'active' : ''}`}>{h.text}</a>
          ))}
        </aside>
      )}
    </div>
  )
}
