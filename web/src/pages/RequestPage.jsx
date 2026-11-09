// One request (D-047): how a question was searched, in the order it ran — the breakdown, which context and why,
// who or what each name matched (and what another context held), the facts kept and left out, meetings, the
// message search (word hits, meaning hits, merged, re-ranked, kept) and the answer. What the answer cited is
// highlighted. Address: #/request/<material id>.
import { useEffect, useState } from 'react'
import { api } from '@/lib/api'
import { href, useRoute } from '@/lib/route'
import { nice } from '@/lib/format'
import { cn } from '@/lib/utils'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Empty, ErrorAlert, Loading, Section } from '@/components/kb'
import TraceView from '@/components/TraceView'

const pct = (x) => (x == null ? '' : `${Math.round(x * 100)}%`)
const when = (iso) => (iso ? new Date(iso).toLocaleString() : '')

function Took({ steps }) {
  const t = steps.filter(Boolean).reduce((n, s) => n + (s.duration_ms || 0), 0)
  return steps.some(Boolean) ? <span className="text-xs font-normal normal-case text-muted-foreground">{Math.round(t)} ms</span> : null
}

function Why({ children }) {
  return <p className="text-xs text-muted-foreground">{children}</p>
}

function Cited({ on, children, className }) {
  return (
    <div className={cn('rounded-md border px-2.5 py-1.5 text-sm', on ? 'border-success/60 bg-success/5' : 'border-border/60', className)}>
      {on && <Badge variant="success" className="mr-1.5">cited</Badge>}{children}
    </div>
  )
}

function Hits({ title, rows, score }) {
  return (
    <div className="min-w-0 flex-1 basis-64 space-y-1">
      <div className="text-xs font-medium">{title}</div>
      {rows.length ? (
        <ol className="space-y-1">
          {rows.map((h) => (
            <li key={h.id} className="flex gap-2 text-xs">
              <span className="w-5 shrink-0 text-right font-mono text-muted-foreground">{h.rank}</span>
              <span className="min-w-0 flex-1 break-words">{h.text}</span>
              <span className="shrink-0 font-mono text-muted-foreground">{score(h)}</span>
            </li>
          ))}
        </ol>
      ) : <Empty>nothing</Empty>}
    </div>
  )
}

export default function RequestPage() {
  const { args } = useRoute()
  const id = args[0]
  const [r, setR] = useState(null)
  const [error, setError] = useState(null)
  const [raw, setRaw] = useState(false)
  useEffect(() => {
    let live = true
    setR(null); setError(null)
    api.request(id).then((x) => live && setR(x), (e) => live && setError(e))
    return () => { live = false }
  }, [id])
  if (error) return <ErrorAlert error={error} />
  if (!r) return <Loading lines={10} />

  const m = r.material
  const steps = r.trace?.step_list || []
  const ctxSteps = steps.filter((s) => s.component === 'context')
  const meant = steps.find((s) => s.action === 'who or what the question means')
  const graph = steps.find((s) => s.component === 'graph')
  const msgs = steps.find((s) => s.component === 'message_vectors')
  const cited = new Set(r.answer?.cited || [])
  const plan = m.plan || {}
  const cons = Object.entries(plan.constraints || {}).filter(([, v]) => v != null && !(Array.isArray(v) && !v.length)
    && v !== 'any')
  const left = graph?.details?.left_out_other_context || {}
  const d = msgs?.details

  return (
    <div className="mx-auto max-w-5xl space-y-4" data-testid="request">
      <a href={href('home')} className="text-xs text-info hover:underline">← all requests</a>

      <Section title="1 · The request" right={r.trace && <span className="text-xs text-muted-foreground">from {r.trace.channel} · {Math.round(r.trace.duration_ms)} ms</span>}>
        <p className="break-words text-base font-medium">{m.question}</p>
        <p className="text-xs text-muted-foreground">{when(m.created_at)}{m.wide && ' · second, wider pass'}</p>
        <div className="mt-3 space-y-1 text-sm">
          <div><span className="text-muted-foreground">names in it: </span>
            {(plan.mentions || []).map((x) => <Badge key={x.text} variant="outline" className="mr-1">{x.text}{x.type && ` · ${x.type}`} · {x.role}</Badge>)}
            {!plan.mentions?.length && <span className="text-muted-foreground">none</span>}
          </div>
          <div><span className="text-muted-foreground">asks for: </span>{plan.ask?.what}
            {plan.ask?.relation && <> · relation <b>{nice(plan.ask.relation)}</b></>}
            {plan.ask?.attribute && <> · detail <b>{plan.ask.attribute}</b></>}
            {plan.ask?.target_type && <> · a <b>{plan.ask.target_type}</b></>}
            {plan.answer_shape && <span className="text-muted-foreground"> · answer as {plan.answer_shape}</span>}
          </div>
          {cons.length > 0 && <div><span className="text-muted-foreground">limits: </span>
            {cons.map(([k, v]) => <Badge key={k} variant="outline" className="mr-1">{nice(k)}: {typeof v === 'object' ? JSON.stringify(v) : String(v)}</Badge>)}</div>}
          {plan.expansions?.length > 0 && <div><span className="text-muted-foreground">also searched as: </span>{plan.expansions.join(', ')}</div>}
        </div>
        {m.warnings?.length > 0 && <ul className="mt-2 space-y-0.5">{m.warnings.map((w) => <li key={w} className="text-xs text-warning">⚠ {w}</li>)}</ul>}
      </Section>

      <Section title="2 · Context" right={<Took steps={ctxSteps} />}>
        <p className="text-sm" data-testid="searched">Searched: <b>{m.searched}</b></p>
        <div className="mt-2 grid gap-2 text-xs sm:grid-cols-2">
          <div className="rounded-md border p-2"><div className="text-muted-foreground">remembered before (from your AI app)</div>
            {m.memory_in?.context ? <>{m.memory_in.context} <span className="text-muted-foreground">({m.memory_in.set_by === 'owner' ? 'you said' : 'from the last answers'})</span></>
              : m.memory_in?.came_from ? <>nothing · last answer came from {m.memory_in.came_from} ({m.memory_in.in_a_row} in a row)</> : 'nothing'}</div>
          <div className="rounded-md border p-2"><div className="text-muted-foreground">remembered after (for the next question)</div>
            {m.context_memory?.context ? <>{m.context_memory.context} <span className="text-muted-foreground">({m.context_memory.set_by === 'owner' ? 'you said' : 'from the last answers'})</span></>
              : m.context_memory?.came_from ? <>nothing · this answer came from {m.context_memory.came_from} ({m.context_memory.in_a_row} in a row)</> : 'nothing'}</div>
        </div>
        {ctxSteps.find((s) => s.output?.outranked_by) && <Why>“{ctxSteps.find((s) => s.output?.outranked_by).output.outranked_by}” is outside the remembered context, so this question searched everywhere.</Why>}
      </Section>

      <Section title="3 · Who or what it means" right={<Took steps={[meant]} />}>
        <div className="space-y-3">
          {(meant?.output || m.resolved.map((x) => ({ text: x.text, found: x.matches, note: x.note }))).map((x) => (
            <div key={x.text}>
              <div className="text-sm"><b>“{x.text}”</b>{x.ambiguous && <Badge variant="warning" className="ml-1.5">may mean several</Badge>}</div>
              {x.note && <Why>{x.note}</Why>}
              <ul className="mt-1 space-y-1">
                {(x.found || []).map((f, i) => (
                  <li key={i} className="flex flex-wrap items-center gap-2 text-sm">
                    <span>{f.name}</span><Badge variant="outline">{f.type}</Badge>
                    <span className="text-xs text-muted-foreground">by {nice(f.method)} · score {Math.round(f.score)}</span>
                    <Badge variant={f.clear ? 'success' : 'warning'}>{f.clear ? 'clear match' : 'loose match'}</Badge>
                    {f.possibly_same_as && <Badge variant="info">possibly a duplicate</Badge>}
                  </li>
                ))}
                {!(x.found || []).length && <li><Empty>no match</Empty></li>}
              </ul>
              {x.left_out_other_context?.length > 0 && (
                <Why>Left out, in another context: {x.left_out_other_context.map((f) => `${f.name} (${f.type})`).join(', ')}</Why>)}
            </div>
          ))}
          {!(meant?.output || m.resolved).length && <Empty>The question names no one and nothing.</Empty>}
        </div>
      </Section>

      <Section title={`4 · Facts · ${m.facts.length} kept`} right={<Took steps={[graph]} />}>
        <div className="space-y-1">
          {m.facts.map((f) => (
            <Cited key={f.id} on={cited.has(f.id)}>{f.text}
              {f.status !== 'confirmed' && <Badge variant="warning" className="ml-1.5">{f.status}</Badge>}
              {f.inferred_from?.length > 0 && <Badge variant="info" className="ml-1.5">worked out</Badge>}</Cited>
          ))}
          {!m.facts.length && <Empty>No facts fit.</Empty>}
        </div>
        {Object.keys(m.excluded_facts || {}).length > 0 && (
          <Why>Left out: {Object.entries(m.excluded_facts).map(([why, n]) => `${n} ${why}`).join(' · ')}</Why>)}
      </Section>

      <Section title={`5 · Meetings and schedules · ${m.encounters.length + m.schedules.length}`}>
        <div className="space-y-1">
          {m.encounters.map((e) => (
            <Cited key={e.id} on={cited.has(e.id)}>
              <span className="font-mono text-xs">{e.occurred_on}</span> {e.title || nice(e.kind)} · {e.people.join(', ')}
              {e.status !== 'happened' && <Badge variant="outline" className="ml-1.5">{e.status}</Badge>}</Cited>
          ))}
          {m.schedules.map((s) => (
            <Cited key={s.id} on={cited.has(s.id)}>{s.title} · {s.rule}{s.next_dates?.length > 0 && <span className="text-xs text-muted-foreground"> · next {s.next_dates.join(', ')}</span>}</Cited>
          ))}
          {!m.encounters.length && !m.schedules.length && <Empty>None.</Empty>}
        </div>
        {(left.meetings > 0 || left.schedules > 0) && <Why>Left out, from another context: {left.meetings} meetings, {left.schedules} schedules.</Why>}
      </Section>

      <Section title={`6 · Messages · ${m.passages.length} passages kept`} right={<Took steps={[msgs]} />}>
        {!m.searched_messages ? <Empty>Messages were not searched for this question.</Empty> : (
          <div className="space-y-4">
            {(d?.searches || []).map((s, i) => (
              <div key={i} className="space-y-2">
                <Why>{s.limited_to_messages != null
                  ? `${i ? 'Then all messages' : `Limited to the ${s.limited_to_messages} messages that involve the things asked about`}`
                  : i ? 'Then all messages (too few found among those of the things asked about)' : 'All messages'}
                  {d.context_filter && Object.keys(d.context_filter).length > 0 && ', only accounts of the context searched'}.</Why>
                <div className="flex flex-wrap gap-4">
                  <Hits title={`Word index · ${s.words.hits} hits`} rows={s.words.top} score={(h) => h.score} />
                  <Hits title={`Meaning (vectors) · ${s.meaning.in_filters} of ${s.meaning.nearest} nearest`} rows={s.meaning.top} score={(h) => h.similarity} />
                </div>
              </div>
            ))}
            {d?.fused?.length > 0 && (
              <div>
                <div className="text-xs font-medium">Merged (both lists, by rank)</div>
                <ol className="mt-1 space-y-0.5">{d.fused.map((f) => (
                  <li key={f.id} className="flex gap-2 text-xs"><span className="w-5 text-right font-mono text-muted-foreground">{f.rank}</span>
                    <span className="font-mono text-muted-foreground">{f.id.slice(-8)}</span><span>{f.how.join(' + ')}</span>
                    <span className="ml-auto font-mono text-muted-foreground">{f.fused}</span></li>))}</ol>
              </div>
            )}
            {d?.reranked && <Why>Re-ranked by {d.reranked.model} ({d.reranked.pool} passages){!d.reranked.scores && ': unavailable, kept in search order'}.</Why>}
            <div className="space-y-1">
              <div className="text-xs font-medium">Kept</div>
              {m.passages.map((p) => (
                <Cited key={p.id} on={cited.has(p.id)}>
                  <div className="mb-0.5 flex flex-wrap gap-2 text-xs text-muted-foreground">
                    <Badge variant="outline">{p.channel}</Badge><span>{p.how_matched.join(' + ')}</span><span>score {p.score}</span>
                    {p.unprocessed && <Badge variant="warning">not processed yet</Badge>}
                    {p.disputed && <Badge variant="destructive">disputed</Badge>}
                    <a href={href('message', p.source_id)} className="ml-auto text-info hover:underline">open message</a>
                  </div>
                  <span className="break-words">{p.text}</span>
                </Cited>
              ))}
              {!m.passages.length && <Empty>No passages.</Empty>}
            </div>
          </div>
        )}
      </Section>

      <Section title="7 · Answer">
        {!r.answer ? <Empty>No answer was recorded from this (your AI app may have answered without recording it).</Empty> : (
          <div className="space-y-2">
            <p className="whitespace-pre-wrap break-words text-sm">{r.answer.text}</p>
            <div className="flex flex-wrap gap-2 text-xs text-muted-foreground">
              <span>confidence {pct(r.answer.confidence)}</span><span>{r.answer.cited.length} cited</span>
              <a href={href('answer', r.answer.id)} className="text-info hover:underline">open answer</a>
            </div>
            {r.answer.caveats?.length > 0 && <ul>{r.answer.caveats.map((c) => <li key={c} className="text-xs text-warning">⚠ {c}</li>)}</ul>}
          </div>
        )}
        {r.second_pass && <Why>The answer was weak, so a second, wider pass ran: <a href={href('request', r.second_pass)} className="text-info hover:underline">open it</a>.</Why>}
        {r.first_pass && <Why>This is the second pass of <a href={href('request', r.first_pass)} className="text-info hover:underline">the first search</a>.</Why>}
        {m.notes?.length > 0 && <ul className="mt-2 space-y-0.5">{m.notes.map((n) => <li key={n} className="text-xs text-muted-foreground">· {n}</li>)}</ul>}
      </Section>

      {r.trace && (
        <div>
          <Button variant="secondary" size="sm" onClick={() => setRaw(!raw)}>{raw ? 'Hide' : 'Show'} every step (raw trace)</Button>
          {raw && <div className="mt-2"><TraceView trace={r.trace} /></div>}
        </div>
      )}
    </div>
  )
}
