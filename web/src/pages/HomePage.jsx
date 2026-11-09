// Home, the start page (D-047): first the incoming data — where messages are on their way into memory and what
// waits for the AI or the owner, each stage linking to where it is acted on — then every question asked, newest
// first, each opening how it was searched (#/request/<material id>).
import { useEffect, useState } from 'react'
import { ArrowRight, Bot } from 'lucide-react'
import { useKb } from '@/store/kb'
import { api } from '@/lib/api'
import { href } from '@/lib/route'
import { cn } from '@/lib/utils'
import { Alert, AlertDescription } from '@/components/ui/alert'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Empty, ErrorAlert, Loading, Section } from '@/components/kb'

const sum = (o) => Object.values(o || {}).reduce((n, v) => n + (typeof v === 'number' ? v : 0), 0)
const ago = (min) => (min == null ? null : min < 60 ? `${Math.round(min)} min` : min < 2880 ? `${Math.round(min / 60)} h`
  : `${Math.round(min / 1440)} days`)
const pct = (x) => (x == null ? '' : `${Math.round(x * 100)}%`)
const when = (iso) => (iso ? new Date(iso).toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' }) : '')

function Stage({ n, title, count, lines, link, linkLabel, alert, testid }) {
  return (
    <a href={link} data-testid={testid}
      className={cn('group flex min-w-0 flex-1 basis-40 flex-col gap-1 rounded-lg border p-3 transition hover:border-foreground/30',
        alert && 'border-warning/60 bg-warning/5')}>
      <span className="text-xs text-muted-foreground">{n}. {title}</span>
      <span className="font-mono text-2xl" data-testid={`${testid}-count`}>{count}</span>
      {lines.filter(Boolean).map((l) => <span key={l} className="text-xs text-muted-foreground">{l}</span>)}
      <span className="mt-auto flex items-center gap-1 pt-1 text-xs text-info group-hover:underline">
        {linkLabel} <ArrowRight className="h-3 w-3" />
      </span>
    </a>
  )
}

function Incoming() {
  const { overview: o, changed } = useKb()
  const [st, setSt] = useState(null)
  useEffect(() => {
    let live = true
    api.ingestStatus().then((r) => live && setSt(r), () => live && setSt(false))
    return () => { live = false }
  }, [changed])
  if (!o || st === null) return <Loading lines={4} />
  const tiers = o.messages || {}
  const tasks = (k) => ({ waiting: 0, claimed: 0, ...((st && st[k]) || {}) })
  const aiWaiting = sum(Object.fromEntries(Object.entries(o.ai_tasks || {}).map(([k, v]) => [k, v.waiting || 0])))
  const runs = Object.entries(o.connectors?.last_runs || {})
  const failed = runs.filter(([, r]) => r.outcome !== 'ok').length
  const forYou = (o.waiting?.total || 0) + (o.unconfirmed_claims || 0)
  const t = tasks('triage_tasks'), x = tasks('extract_tasks'), d = tasks('dedupe_tasks')
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap gap-2" data-testid="stages">
        <Stage n={1} testid="stage-arrived" title="Arrived" count={sum(tiers)} link={href('status')} linkLabel="Connectors"
          lines={[runs.length ? `${runs.length} connector${runs.length > 1 ? 's' : ''} ran${failed ? `, ${failed} failed` : ''}` : 'no connector runs yet',
            'messages in total']} alert={failed > 0} />
        <Stage n={2} testid="stage-unsorted" title="Stored, not sorted" count={tiers.inbox || 0} link={href('messages')} linkLabel="Messages"
          lines={[`${t.waiting} sorting task${t.waiting === 1 ? '' : 's'} waiting${t.claimed ? `, ${t.claimed} taken` : ''}`,
            st?.oldest_inbox_minutes != null && `oldest waits ${ago(st.oldest_inbox_minutes)}`]} />
        <Stage n={3} testid="stage-facts" title="Kept, facts not found yet" count={tiers.staged || 0} link={href('messages')} linkLabel="Messages"
          lines={[`${x.waiting} fact-finding task${x.waiting === 1 ? '' : 's'} waiting${x.claimed ? `, ${x.claimed} taken` : ''}`,
            d.waiting ? `${d.waiting} duplicate check${d.waiting === 1 ? '' : 's'} waiting` : null,
            st?.oldest_staged_minutes != null && `oldest waits ${ago(st.oldest_staged_minutes)}`]} />
        <Stage n={4} testid="stage-you" title="Waiting for you" count={forYou} link={href('review')} linkLabel="To review"
          alert={forYou > 0 || (o.contexts?.to_confirm || 0) > 0}
          lines={[`${o.waiting?.total || 0} to decide, ${o.unconfirmed_claims || 0} unconfirmed`,
            o.contexts?.to_confirm ? `${o.contexts.to_confirm} new account${o.contexts.to_confirm > 1 ? 's' : ''} to confirm (kb contexts)` : null]} />
        <Stage n={5} testid="stage-memory" title="In memory" count={sum(o.entries)} link={href('memory')} linkLabel="Memory"
          lines={[`entries · ${o.facts || 0} facts · ${o.events || 0} events`, tiers.archive ? `${tiers.archive} messages done` : null]} />
      </div>
      {aiWaiting > 0 && (
        <Alert data-testid="ai-waiting">
          <Bot className="h-4 w-4" />
          <AlertDescription className="text-sm">
            <b>{aiWaiting} task{aiWaiting > 1 ? 's' : ''} wait for your AI app.</b> Sorting and finding facts are done by your AI:
            ask it to work through the memory&apos;s tasks (it uses <code className="font-mono">next_tasks</code>). Until then the
            messages can be searched, but nothing is learned from them.
          </AlertDescription>
        </Alert>
      )}
    </div>
  )
}

function AnswerState({ a, second }) {
  if (!a) return <Badge variant="outline">not answered</Badge>
  if (a.needs_clarification) return <Badge variant="info">asked back</Badge>
  return (
    <span className="flex items-center gap-1">
      <Badge variant={a.weak ? 'warning' : 'success'}>answered {pct(a.confidence)}</Badge>
      {second && <Badge variant="outline">second pass</Badge>}
    </span>
  )
}

function Requests() {
  const changed = useKb((s) => s.changed)
  const [pages, setPages] = useState(null)
  const [error, setError] = useState(null)
  useEffect(() => {
    let live = true
    api.requests({ limit: 30 }).then((r) => live && setPages([r]), (e) => live && setError(e))
    return () => { live = false }
  }, [changed])
  const rows = pages?.flatMap((p) => p.requests) || []
  const more = async () => setPages([...pages, await api.requests({ limit: 30, offset: rows.length })])
  if (error) return <ErrorAlert error={error} />
  if (!pages) return <Loading lines={6} />
  return (
    <Section title={`Requests · ${pages[0].total} in the last ${pages[0].kept_days} days`}>
      <ul className="divide-y divide-border/60" data-testid="request-list">
        {rows.map((r) => (
          <li key={r.material_id}>
            <a href={href('request', r.material_id)} className="block break-words py-2 hover:bg-secondary/40">
              <div className="flex flex-wrap items-baseline gap-2">
                <span className="text-info">{r.question}</span>
                <span className="ml-auto"><AnswerState a={r.answer} second={r.second_pass} /></span>
              </div>
              {r.answer && <p className="line-clamp-1 text-sm text-muted-foreground">{r.answer.first_line}</p>}
              <div className="mt-0.5 flex flex-wrap gap-x-3 text-xs text-muted-foreground">
                <span>{when(r.created_at)}</span>
                {r.channel && <span>from {r.channel}</span>}
                <span>searched {r.searched}</span>
                <span>{r.things} things · {r.facts} facts · {r.meetings} meetings · {r.passages} passages</span>
                {r.warnings > 0 && <Badge variant="warning">{r.warnings} warning{r.warnings > 1 ? 's' : ''}</Badge>}
              </div>
            </a>
          </li>
        ))}
        {!rows.length && <li><Empty>No questions in the last {pages[0].kept_days} days. Questions come through your AI app.</Empty></li>}
      </ul>
      {rows.length < pages[0].total && <Button variant="secondary" size="sm" className="mt-2" onClick={more}>Show more</Button>}
    </Section>
  )
}

export default function HomePage() {
  return (
    <div className="mx-auto max-w-5xl space-y-6">
      <section className="space-y-2">
        <h2 className="text-sm font-semibold">Incoming data</h2>
        <p className="text-xs text-muted-foreground">Each message moves left to right: stored as it came, sorted by your AI, facts found,
          checked (risky ones wait for you), then in memory.</p>
        <Incoming />
      </section>
      <section className="space-y-2">
        <h2 className="text-sm font-semibold">Questions asked</h2>
        <p className="text-xs text-muted-foreground">Newest first. Open one to see how it was searched and why it got its answer.</p>
        <Requests />
      </section>
    </div>
  )
}
