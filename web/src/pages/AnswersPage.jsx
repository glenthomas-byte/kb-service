// Answers (plan 11.1): the answers the owner's AI recorded, newest first (`list_answers`), and one answer in full
// (`get_answer`): question, breakdown, answer, each citation in words, caveats, and the path it took (its traces).
// Addresses: #/answers, #/answer/<id>.
import { useEffect, useState } from 'react'
import { Search } from 'lucide-react'
import { useKb } from '@/store/kb'
import { api } from '@/lib/api'
import { day, nice } from '@/lib/format'
import { href, useRoute } from '@/lib/route'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Empty, ErrorAlert, Loading, Section } from '@/components/kb'
import TraceView from '@/components/TraceView'

const pct = (x) => (x == null ? '' : `${Math.round(x * 100)}%`)

export function AnswersPage() {
  const changed = useKb((s) => s.changed)
  const [q, setQ] = useState('')
  const [pages, setPages] = useState(null)
  const [error, setError] = useState(null)
  useEffect(() => {
    let live = true
    const t = setTimeout(() => api.listAnswers({ q: q.trim() || null, limit: 30 })
      .then((r) => live && setPages([r]), (e) => live && setError(e)), 250)
    return () => { live = false; clearTimeout(t) }
  }, [q, changed])
  const more = async () => {
    const last = pages[pages.length - 1]
    setPages([...pages, await api.listAnswers({ q: q.trim() || null, limit: 30, cursor: last.next_cursor })])
  }
  const rows = pages?.flatMap((p) => p.answers) || []
  return (
    <div className="mx-auto max-w-4xl space-y-4">
      <div className="relative">
        <Search className="absolute left-3 top-2.5 h-4 w-4 text-muted-foreground" />
        <Input className="pl-9" value={q} onChange={(e) => setQ(e.target.value)} placeholder="Words in the question or answer" data-testid="answer-search" />
      </div>
      <p className="text-xs text-muted-foreground">Questions are asked through your AI; every answer it records shows up here.</p>
      <ErrorAlert error={error} />
      {!pages ? <Loading lines={8} /> : (
        <Section title={`${pages[0].total} answer${pages[0].total === 1 ? '' : 's'}`}>
          <ul className="divide-y divide-border/60" data-testid="answer-list">
            {rows.map((a) => (
              <li key={a.id} className="break-words py-2">
                <a href={href('answer', a.id)} className="text-info hover:underline">{a.question}</a>
                <p className="line-clamp-2 text-sm text-muted-foreground">{a.first_line}</p>
                <div className="mt-0.5 flex flex-wrap gap-2 text-xs text-muted-foreground">
                  <span>{day(a.created_at)}</span><span>{a.cited} cited</span>{a.confidence != null && <span>confidence {pct(a.confidence)}</span>}
                  {a.caveats > 0 && <Badge variant="warning">{a.caveats} caveat{a.caveats > 1 ? 's' : ''}</Badge>}
                  {a.needs_clarification && <Badge variant="info">asked back</Badge>}
                </div>
              </li>
            ))}
            {!rows.length && <li><Empty>No answers yet.</Empty></li>}
          </ul>
          {pages[pages.length - 1].next_cursor && <Button variant="secondary" size="sm" className="mt-2" onClick={more}>Show more</Button>}
        </Section>
      )}
    </div>
  )
}

// The breakdown the answer was built from (the question plan), in words.
function Breakdown({ plan }) {
  if (!plan || !Object.keys(plan).length) return <Empty>Not kept.</Empty>
  const c = plan.constraints || {}
  const rows = [
    ['about', (plan.mentions || []).map((m) => `${m.text}${m.type ? ` (${nice(m.type)})` : ''}`).join(', ')],
    ['asks', [plan.ask?.what, plan.ask?.relation && `relation ${nice(plan.ask.relation)}`, plan.ask?.attribute && `detail ${nice(plan.ask.attribute)}`].filter(Boolean).join(' · ')],
    ['when', c.time ? [c.time.from, c.time.to].filter(Boolean).join(' – ') : c.as_of ? `as of ${c.as_of}` : ''],
    ['status', c.status && c.status !== 'any' ? c.status : ''],
    ['shape', nice(plan.answer_shape)],
    ['also searched', (plan.expansions || []).join(', ')],
  ].filter(([, v]) => v)
  return (
    <dl className="space-y-1 text-sm">
      {rows.map(([k, v]) => <div key={k} className="flex gap-3"><dt className="w-28 shrink-0 text-muted-foreground">{k}</dt><dd className="min-w-0 break-words">{v}</dd></div>)}
    </dl>
  )
}

function Citations({ cites }) {
  if (!cites.length) return <Empty>Nothing cited.</Empty>
  const KIND = { fact: 'fact', event: 'event', schedule: 'schedule', passage: 'message', unknown: 'gone' }
  return (
    <ol className="space-y-2" data-testid="citations">
      {cites.map((c, i) => (
        <li key={c.id} className="flex gap-2 text-sm">
          <span className="w-5 shrink-0 text-right font-mono text-xs text-muted-foreground">{i + 1}</span>
          <div className="min-w-0 flex-1">
            <Badge variant={c.kind === 'unknown' ? 'destructive' : 'outline'} className="mr-2">{KIND[c.kind] || c.kind}</Badge>
            <span className={c.kind === 'passage' ? 'whitespace-pre-wrap text-muted-foreground' : ''}>{c.kind === 'passage' ? `“${c.text}”` : c.text}</span>
            <div className="mt-0.5 flex flex-wrap gap-3 text-xs">
              {c.source_id && <a href={href('message', c.source_id)} className="text-info hover:underline">message</a>}
              {c.entry_ids?.map((e) => <a key={e} href={href('entry', e)} className="text-info hover:underline">fix on its entry</a>).slice(0, 1)}
            </div>
          </div>
        </li>
      ))}
    </ol>
  )
}

function Path({ ids }) {
  const [traces, setTraces] = useState({})
  useEffect(() => {
    let live = true
    for (const t of ids) api.trace(t).then((r) => live && setTraces((x) => ({ ...x, [t]: r })), () => live && setTraces((x) => ({ ...x, [t]: false })))
    return () => { live = false }
  }, [ids])
  if (!ids.length) return <Empty>Not kept for answers recorded before the web app (Phase 11).</Empty>
  return (
    <div className="space-y-4">
      {ids.map((t) => traces[t] === undefined ? <Loading key={t} lines={3} />
        : traces[t] === false ? <Empty key={t}>Trace {t} is no longer kept.</Empty>
        : <div key={t}><a href={href('trace', t)} className="text-xs text-info hover:underline">{traces[t].kind} · open on its own</a><TraceView trace={traces[t]} /></div>)}
    </div>
  )
}

export function AnswerPage() {
  const [id] = useRoute().args
  const [a, setA] = useState(null)
  const [error, setError] = useState(null)
  useEffect(() => {
    let live = true
    setA(null); setError(null)
    api.answer(id).then((r) => live && setA(r), (e) => live && setError(e))
    return () => { live = false }
  }, [id])
  if (error) return <ErrorAlert error={error} />
  if (!a) return <Loading lines={10} />
  return (
    <div className="mx-auto max-w-5xl space-y-4">
      <div>
        <h2 className="text-xl font-semibold" data-testid="answer-question">{a.question}</h2>
        <p className="text-xs text-muted-foreground">
          {new Date(a.created_at).toLocaleString()} · {a.model || a.executor}{a.confidence != null && ` · confidence ${pct(a.confidence)}`}
          {a.wide && ' · wide search'}
        </p>
      </div>
      <Section title="Answer">
        <p className="whitespace-pre-wrap text-sm leading-relaxed" data-testid="answer-text">{a.text}</p>
        {a.needs_clarification && <p className="mt-2 text-sm text-info">Asked back: {a.needs_clarification}</p>}
        {a.caveats.length > 0 && (
          <ul className="mt-3 space-y-0.5 text-sm text-warning">{a.caveats.map((c, i) => <li key={i}>⚠ {c}</li>)}</ul>
        )}
      </Section>
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-[1fr_320px] [&>*]:min-w-0">
        <Section title="What it cited"><Citations cites={a.citations} /></Section>
        <Section title="Breakdown"><Breakdown plan={a.decomposition} /></Section>
      </div>
      <Section title="Path taken"><Path ids={a.trace_ids} /></Section>
    </div>
  )
}
