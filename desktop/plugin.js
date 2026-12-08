/**
 * GH Guard — Desktop pane (unified half of the gh-guard agent plugin).
 * Save as: <hermes home>/plugins/gh-guard/desktop/plugin.js
 * Plain ESM via jsx() calls — no JSX syntax, no build step.
 */
import {
  Badge,
  Button,
  ErrorState,
  Input,
  PALETTE_AREA,
  ROUTES_AREA,
  ScrollArea,
  SegmentedControl,
  SIDEBAR_NAV_AREA,
  Skeleton,
  Streamdown,
  Textarea,
  host,
  usePluginI18n
} from '@hermes/plugin-sdk'
import { useState } from 'react'
import { jsx, jsxs } from 'react/jsx-runtime'

const ID = 'gh-guard'

function shortScore(score) {
  if (typeof score !== 'number') return ''
  return score <= 1 ? score.toFixed(2) : `${Math.round(score)}/100`
}

function escapeRe(s) {
  return String(s).replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
}

function highlightText(text, terms, phrase) {
  const str = String(text || '')
  if (!str) return str
  const pats = []
  const ph = String(phrase || '').trim()
  if (ph) pats.push(escapeRe(ph))
  ;(terms || [])
    .filter(w => w && w.length >= 2)
    .slice()
    .sort((a, b) => b.length - a.length)
    .forEach(w => pats.push(`\\b${escapeRe(w)}\\b`))
  if (!pats.length) return str
  const re = new RegExp(`(${pats.join('|')})`, 'gi')
  const fullRe = new RegExp(`^(?:${pats.join('|')})$`, 'i')
  return str.split(re).map((p, i) =>
    fullRe.test(p)
      ? jsx('mark', { key: i, style: { background: 'rgba(245, 158, 11, 0.22)', color: 'inherit', borderRadius: '3px', padding: '0 2px' }, children: p })
      : p
  )
}

function stripMd(text) {
  return String(text || '')
    .replace(/!\[([^\]]*)\]\([^)]*\)/g, '$1')
    .replace(/\[([^\]]+)\]\([^)]*\)/g, '$1')
    .replace(/^#{1,6}\s+/gm, '')
    .replace(/\*\*([^*]+)\*\*/g, '$1')
    .replace(/__([^_]+)__/g, '$1')
    .replace(/`([^`]+)`/g, '$1')
    .replace(/^\s*[-*+]\s+/gm, '')
    .replace(/\|/g, ' · ')
    .replace(/\s+/g, ' ')
    .trim()
}

function ReviewSection({ title, section, renderItem, limit = 5 }) {
  if (!section) return null
  const items = Array.isArray(section.items) ? section.items : []
  if (section.status !== 'failed' && !items.length) return null
  const total = typeof section.total === 'number' ? section.total : items.length
  const header = section.status === 'failed' ? title : `${title} (${total})`
  const rows = [jsx('div', { key: 'h', className: 'text-[0.6875rem] font-semibold tracking-wide text-(--ui-text-tertiary)', children: header })]
  if (section.status === 'failed') {
    const msg = (section.error && section.error.message) || 'failed to load'
    rows.push(jsx('div', { key: 'e', className: 'text-[0.75rem] text-(--ui-text-quaternary)', children: `failed to load: ${msg}` }))
  } else {
    items.slice(0, limit).forEach((it, i) =>
      rows.push(jsx('div', { key: i, className: 'break-words text-[0.75rem] leading-relaxed text-(--ui-text-secondary)', children: renderItem(it) }))
    )
    if (total > limit) {
      rows.push(jsx('div', { key: 'more', className: 'text-[0.75rem] text-(--ui-text-quaternary)', children: `+${total - limit} more — see the full list on GitHub` }))
    }
  }
  return jsx('div', { className: 'flex flex-col gap-1 border-t border-(--ui-stroke-secondary) pt-2 first:border-t-0 first:pt-0', children: rows })
}

function ReviewPanel({ review, terms, phrase }) {
  const d = review.detail || {}
  const secs = review.sections || {}
  const rows = []
  if (d.url) {
    rows.push(jsx('a', {
      key: 'gh', href: d.url, target: '_blank', rel: 'noreferrer',
      className: 'text-[0.75rem] font-medium text-(--ui-text-secondary) hover:underline',
      children: 'Open on GitHub ↗'
    }))
  }
  if (d.body_md) {
    rows.push(jsx('div', { key: 'body', className: 'line-clamp-6 break-words text-[0.8125rem] leading-relaxed text-(--ui-text-secondary)', children: jsx(Streamdown, { children: d.body_md }) }))
  } else if (d.body_excerpt) {
    rows.push(jsx('div', { key: 'body', className: 'line-clamp-6 break-words text-[0.8125rem] leading-relaxed text-(--ui-text-secondary)', children: highlightText(stripMd(d.body_excerpt), terms, phrase) }))
  }
  if (Array.isArray(review.linked_issues) && review.linked_issues.length) {
    rows.push(jsx('div', { key: 'linked', className: 'text-[0.75rem] text-(--ui-text-tertiary)', children: `Linked to: ${review.linked_issues.map(n => `#${n}`).join(', ')}` }))
  }
  rows.push(jsx(ReviewSection, {
    key: 'files', title: 'Files',
    section: secs.files,
    renderItem: f => `${f.filename} (${f.status || ''} +${f.additions ?? 0} −${f.deletions ?? 0})`
  }))
  rows.push(jsx(ReviewSection, {
    key: 'commits', title: 'Commits', limit: 3,
    section: secs.commits,
    renderItem: cm => `${cm.sha} ${cm.message || ''}${cm.author ? ` — ${cm.author}` : ''}`
  }))
  rows.push(jsx(ReviewSection, {
    key: 'reviews', title: 'Reviews', limit: 3,
    section: secs.reviews,
    renderItem: rv => jsxs('span', { children: [
      jsx('span', { className: 'font-medium', children: `${rv.user || '?'} · ${rv.state || ''} ` }),
      highlightText(stripMd(rv.excerpt || ''), terms, phrase)
    ] })
  }))
  rows.push(jsx(ReviewSection, {
    key: 'comments', title: 'Comments', limit: 3,
    section: secs.comments,
    renderItem: cm => jsxs('span', { children: [
      jsx('span', { className: 'font-medium', children: `${cm.user || '?'}: ` }),
      highlightText(stripMd(cm.excerpt || ''), terms, phrase)
    ] })
  }))
  rows.push(jsx(ReviewSection, {
    key: 'timeline', title: 'Timeline',
    section: secs.timeline,
    renderItem: ev => {
      let s = ev.event || ''
      if (ev.label) s += ` (${ev.label})`
      if (ev.source_number) s += ` — #${ev.source_number} ${ev.source_title || ''}`
      if (ev.actor) s += ` · ${ev.actor}`
      return s
    }
  }))
  return jsx('div', { className: 'flex flex-col gap-2 border-t border-(--ui-stroke-secondary) pt-2', children: rows })
}

function CandidateCard({ c, kind, terms = [], phrase = '', onReview = null }) {
  const rt = usePluginI18n(ID)
  const [open, setOpen] = useState(false)
  const [review, setReview] = useState(null)
  const [rLoading, setRLoading] = useState(false)
  const [rError, setRError] = useState('')

  async function toggleReview() {
    if (open) { setOpen(false); return }
    setOpen(true)
    if (review || rLoading || !onReview) return
    setRLoading(true)
    setRError('')
    try {
      const r = await onReview(c.number)
      if (r && r.error) setRError((r.error && r.error.message) || rt('reviewFailed'))
      else setReview(r)
    } catch (e) {
      setRError(e && e.message ? String(e.message) : rt('reviewFailed'))
    } finally {
      setRLoading(false)
    }
  }

  const isPR = kind === 'prs'
  const head = jsxs('div', {
    className: 'flex flex-wrap items-center gap-1.5',
    children: [
      jsx('a', {
        href: c.url || undefined,
        target: '_blank',
        rel: 'noreferrer',
        onClick: e => { e.preventDefault(); toggleReview() },
        className: 'min-w-0 flex-1 truncate font-medium text-(--ui-text-secondary) hover:text-foreground hover:underline',
        children: [`#${c.number} `, highlightText(c.title || '(untitled)', terms, phrase)]
      }),
      jsx(Badge, { children: `${c.match || c.fit || ''} · ${shortScore(c.score ?? c.fitScore)}` }),
      onReview ? jsx(Button, { variant: 'text', onClick: toggleReview, children: open ? rt('reviewClose') : rt('reviewOpen') }) : null
    ]
  })

  const metaBits = []
  if (isPR) {
    if (c.author) metaBits.push(c.author)
    if (c.draft) metaBits.push('draft')
    if (c.mergeable_state) metaBits.push(c.mergeable_state)
    if (typeof c.additions === 'number') metaBits.push(`+${c.additions} −${c.deletions ?? 0}`)
    if (typeof c.changed_files_count === 'number') metaBits.push(`${c.changed_files_count} files`)
    if (c.head_ref) metaBits.push(`${c.head_ref} → ${c.base_ref || 'main'}`)
    if (c.merged) metaBits.push('merged')
  } else if (kind === 'suggest') {
    metaBits.push(`effort: ${c.effort || '-'}`)
    metaBits.push(`${c.comments ?? 0} comments`)
  } else {
    if (c.state) metaBits.push(c.state)
  }

  const children = [head]
  if (c.explanation) {
    children.push(jsx('div', { className: 'text-(--ui-text-secondary)', children: highlightText(c.explanation, terms, phrase) }))
  } else if (c.note) {
    children.push(jsx('div', { className: 'text-(--ui-text-secondary)', children: highlightText(c.note, terms, phrase) }))
  }
  if (c.body_excerpt) {
    children.push(jsx('div', { className: 'line-clamp-3 text-(--ui-text-quaternary)', children: highlightText(stripMd(c.body_excerpt), terms, phrase) }))
  }
  if (metaBits.length) {
    children.push(jsx('div', { className: 'text-[0.6875rem] text-(--ui-text-quaternary)', children: metaBits.join(' · ') }))
  }
  if (Array.isArray(c.files_sample) && c.files_sample.length) {
    children.push(jsx('div', {
      className: 'truncate font-mono text-[0.625rem] text-(--ui-text-quaternary)',
      children: c.files_sample.join('  ')
    }))
  }
  const chips = [...(c.labels || []), ...(c.reasons || [])].slice(0, 8)
  if (chips.length) {
    children.push(jsx('div', {
      className: 'flex flex-wrap gap-1',
      children: chips.map((x, i) => jsx(Badge, { key: `${x}-${i}`, children: x }))
    }))
  }

  if (open) {
    if (rLoading) {
      children.push(jsx(Skeleton, { className: 'h-20 w-full' }))
    } else if (rError) {
      children.push(jsx('div', { className: 'text-(--ui-text-tertiary)', children: `${rt('reviewFailed')}: ${rError}` }))
    } else if (review) {
      children.push(jsx(ReviewPanel, { review, terms, phrase }))
    }
  }

  return jsx('div', {
    className: 'flex flex-col gap-1.5 rounded-lg border border-(--ui-stroke-secondary) p-2.5',
    children
  })
}

function normalizeRepoInput(value) {
  let v = String(value || '').trim()
  v = v.replace(/^https?:\/\/(www\.)?github\.com\//i, '')
  v = v.replace(/^github\.com\//i, '')
  v = v.split(/[?#]/)[0].replace(/\.git$/, '').replace(/\/+$/, '')
  const parts = v.split('/').filter(Boolean)
  if (parts.length >= 2) return `${parts[0]}/${parts[1]}`
  return ''
}

function Pane({ ctx }) {
  const t = usePluginI18n(ID)
  const [repo, setRepo] = useState('')
  const [query, setQuery] = useState('')
  const [mode, setMode] = useState('issues')
  const [numberText, setNumberText] = useState('')
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const [result, setResult] = useState(null)

  async function runCheck(overrides = {}) {
    const effMode = overrides.mode || mode
    const effQuery = overrides.query != null ? overrides.query : query
    const repoNorm = normalizeRepoInput(repo)
    if (!repoNorm) {
      setError(t('repoHint'))
      setResult(null)
      return
    }
    setLoading(true)
    setError('')
    try {
      const body = { mode: effMode, repo: repoNorm, query: effQuery.trim() }
      const num = parseInt(numberText, 10)
      if (effMode === 'issues' && Number.isFinite(num)) body.issue_number = num
      if (effMode === 'prs' && Number.isFinite(num)) body.pr_number = num
      if (effMode === 'suggest' && Array.isArray(overrides.exclude)) body.exclude_numbers = overrides.exclude
      if (effMode !== 'suggest') body.state = 'all'
      const res = await ctx.rest('/check', { method: 'POST', body, timeoutMs: 180000 })
      setResult(res || null)
      if (res && res.error) setError(res.message || res.error)
    } catch (e) {
      setError(e && e.message ? String(e.message) : String(e))
      setResult(null)
    } finally {
      setLoading(false)
    }
  }

  function runSuggestFallback() {
    const best = result && result.candidates && result.candidates[0]
    const exclude = []
    if (best && best.number) exclude.push(best.number)
    if (best && Array.isArray(best.linked_issues)) exclude.push(...best.linked_issues)
    setMode('suggest')
    runCheck({ mode: 'suggest', exclude })
  }

  const rec = result && result.recommendation
  const meta = []
  if (result && result.scanned != null) meta.push(`scan ${result.scanned}`)
  if (result && result.pool_size != null) meta.push(`pool ${result.pool_size}`)
  if (result && result.truncated) meta.push('results truncated — narrow the keywords')
  if (result && result.excluded_open_pr_count) meta.push(`${result.excluded_open_pr_count} skipped (already has an open PR)`)
  if (result && result.unchecked_count) meta.push(`${result.unchecked_count} not verified`)

  const bodyChildren = [
    jsx('div', { className: 'flex flex-col gap-1', children: [
      jsx('label', { className: 'text-[0.6875rem] text-(--ui-text-tertiary)', children: t('repo') }),
      jsx(Input, { value: repo, onChange: e => setRepo(e.target.value), placeholder: 'https://github.com/owner/repo' }),
      jsx('div', { className: 'text-[0.6875rem] text-(--ui-text-quaternary)', children: t('repoHelp') })
    ] }),
    jsx(SegmentedControl, {
      value: mode,
      onChange: setMode,
      options: [
        { id: 'issues', label: 'Issues' },
        { id: 'prs', label: 'PRs' },
        { id: 'suggest', label: 'Suggest' }
      ]
    }),
    jsx('div', { className: 'flex flex-col gap-1', children: [
      jsx('label', { className: 'text-[0.6875rem] text-(--ui-text-tertiary)', children: t('query') }),
      jsx(Textarea, {
        value: query,
        onChange: e => setQuery(e.target.value),
        placeholder: t('queryPh'),
        rows: 3
      })
    ] }),
    mode !== 'suggest'
      ? jsx('div', { className: 'flex flex-col gap-1', children: [
          jsx('label', { className: 'text-[0.6875rem] text-(--ui-text-tertiary)', children: t('numberOpt') }),
          jsx(Input, { value: numberText, onChange: e => setNumberText(e.target.value), placeholder: '#123 (optional)' })
        ] })
      : null,
    jsx(Button, { disabled: loading || !repo.trim(), onClick: () => runCheck(), children: loading ? t('checking') : t('check') })
  ]

  if (error) {
    bodyChildren.push(jsx(ErrorState, { title: t('failed'), description: error }))
  } else if (loading) {
    bodyChildren.push(jsx(Skeleton, { className: 'h-24 w-full' }))
    bodyChildren.push(jsx(Skeleton, { className: 'h-24 w-full' }))
  } else if (result && rec) {
    bodyChildren.push(jsx('div', {
      className: 'flex flex-col gap-1 rounded-lg border border-(--ui-stroke-secondary) p-2.5',
      children: [
        jsx('div', { className: 'font-medium', children: rec.message }),
        ...(rec.next_steps || []).map((s, i) => jsx('div', { key: i, className: 'text-(--ui-text-secondary)', children: `• ${s}` })),
        rec.fallback_tool
          ? jsx(Button, { variant: 'text', onClick: runSuggestFallback, children: t('seeSuggestions') })
          : null
      ]
    }))
  }

  if (result && Array.isArray(result.candidates) && result.candidates.length) {
    const hlPhrase = (result.query || query || '').trim()
    const hlTerms = [...new Set(hlPhrase.toLowerCase().split(/[^a-z0-9]+/).filter(Boolean))]
    bodyChildren.push(jsx('div', {
      className: 'flex flex-col gap-2',
      children: result.candidates.map(c => jsx(CandidateCard, {
        key: `${c.number}`, c, kind: mode, terms: hlTerms, phrase: hlPhrase,
        onReview: num => ctx.rest('/review', {
          method: 'POST',
          body: { repo: result.repo || normalizeRepoInput(repo), kind: mode === 'prs' ? 'pr' : 'issue', number: num },
          timeoutMs: 90000
        })
      }))
    }))
  } else if (result && !loading && !error) {
    bodyChildren.push(jsx('div', { className: 'text-(--ui-text-tertiary)', children: t('empty') }))
  }

  if (meta.length) {
    bodyChildren.push(jsx('div', { className: 'text-[0.6875rem] text-(--ui-text-quaternary)', children: meta.join(' · ') }))
  }

  return jsxs('div', {
    className: 'flex h-full w-full min-w-0 flex-col gap-2 p-3 text-sm',
    children: [
      jsx('div', { className: 'font-medium', children: t('paneTitle') }),
      jsx(ScrollArea, { className: 'min-h-0 flex-1', children: jsx('div', { className: 'flex flex-col gap-2', children: bodyChildren }) })
    ]
  })
}

export default {
  id: ID,
  name: 'GH Guard',
  description: 'Pre-submit GitHub duplicate checks and PR-issue suggestions.',
  register(ctx) {
    ctx.i18n.register({
      en: {
        paneTitle: 'GH Guard',
        repo: '🔗 GitHub account/repo link or owner/repo',
        repoHelp: 'Paste any GitHub link — any repo works, not just Hermes.',
        repoHint: 'Please enter a repo too, e.g. https://github.com/owner/repo',
        query: 'Keywords / draft title',
        queryPh: 'e.g. dashboard crash timeout…',
        numberOpt: 'Issue/PR number (optional)',
        check: 'Check duplicates',
        checking: 'Checking…',
        failed: 'Check failed',
        empty: 'No candidates yet. Try other keywords.',
        seeSuggestions: 'See other issue suggestions →',
        reviewOpen: 'Review contents',
        reviewClose: 'Close review',
        reviewFailed: 'Review failed to load',
        chipTip: 'GH Guard — pre-submit GitHub checks',
        hello: 'GH Guard: open the right pane to check for duplicates.'
      },
      id: {
        paneTitle: 'GH Guard',
        repo: '🔗 GitHub account/repo link or owner/repo',
        repoHelp: 'Paste any GitHub link — any repo works, not just Hermes.',
        repoHint: 'Please enter a repo too, e.g. https://github.com/owner/repo',
        query: 'Keywords / draft title',
        queryPh: 'e.g. dashboard crash timeout…',
        numberOpt: 'Issue/PR number (optional)',
        check: 'Check duplicates',
        checking: 'Checking…',
        failed: 'Check failed',
        empty: 'No candidates yet. Try other keywords.',
        seeSuggestions: 'See other issue suggestions →',
        reviewOpen: 'Review contents',
        reviewClose: 'Close review',
        reviewFailed: 'Review failed to load',
        chipTip: 'GH Guard — pre-submit GitHub checks',
        hello: 'GH Guard: open the right pane to check for duplicates.'
      }
    })

    // Full page in the main workspace + left sidebar row (like Security/Jobs).
    ctx.register({
      id: 'page',
      area: ROUTES_AREA,
      data: { path: '/gh-guard' },
      render: () => jsx(Pane, { ctx })
    })

    ctx.register({
      id: 'nav',
      area: SIDEBAR_NAV_AREA,
      order: 60,
      data: { codicon: 'github', label: 'GH Guard', path: '/gh-guard' }
    })

    ctx.register({
      id: 'open',
      area: PALETTE_AREA,
      data: {
        id: 'gh-guard.open',
        label: 'GH Guard: check for duplicates…',
        keywords: ['gh guard', 'github', 'duplicate', 'duplicate check'],
        run: () => host.navigate('/gh-guard')
      }
    })
  }
}
