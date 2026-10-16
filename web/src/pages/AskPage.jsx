import { useEffect, useState } from 'react'
import { useKb } from '@/store/kb'
import { Badge } from '@/components/ui/badge'
import { Checkbox } from '@/components/ui/checkbox'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table'
import { Tabs, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { Textarea } from '@/components/ui/textarea'
import { ErrorAlert, Section, SourceLink } from '@/components/kb'
import TraceView from '@/components/TraceView'

const MODES = [
  { id: 'question', label: 'Question', help: 'The server breaks your question down (one small AI call), finds the material and writes the answer.' },
  { id: 'structured', label: 'Breakdown → answer', help: 'You supply the breakdown as JSON (e.g. from your own AI); the server skips that AI call, finds the material and writes the answer.' },
  { id: 'retrieve', label: 'Breakdown → material only', help: 'You supply the breakdown; the server only finds the material — no server AI at all. Your own AI writes the answer.' },
]

// How the question was read: who/what, what is asked, constraints. Editable as JSON.
function Reading({ plan, source, warnings }) {
  const editPlan = useKb((s) => s.editPlan)
  if (!plan) return null
  const c = plan.constraints || {}
  const rows = [
    ['About', plan.mentions.map((m) => `${m.text}${m.type ? ` (${m.type})` : ''}${m.role !== 'subject' ? ` · ${m.role}` : ''}`).join(', ') || '—'],
    ['Asked', [plan.ask.what, plan.ask.relation && `relation ${plan.ask.relation}`, plan.ask.attribute && `attribute ${plan.ask.attribute}`,
               plan.ask.target_type && `answer is a ${plan.ask.target_type}`].filter(Boolean).join(' · ') || '—'],
    ['When true', c.time ? `${c.time.from || '…'} → ${c.time.to || '…'}` : 'any time'],
    ['Messages received', c.message_time ? `${c.message_time.from || '…'} → ${c.message_time.to || '…'}` : 'any time'],
    ['Other', [c.as_of && `as of ${c.as_of}`, c.status !== 'any' && c.status, c.sources?.length && `sources ${c.sources.join(', ')}`,
               c.domain, `shape ${plan.answer_shape}`].filter(Boolean).join(' · ')],
  ]
  return (
    <Section title="How the question was read"
      right={<div className="flex items-center gap-2">
        <Badge variant={source === 'client' ? 'info' : 'outline'}>{source === 'client' ? 'breakdown supplied' : 'broken down by server AI'}</Badge>
        <Button variant="link" className="h-auto p-0 text-xs" onClick={() => editPlan(plan)}>edit this breakdown →</Button>
      </div>}>
      <dl className="grid grid-cols-[max-content_1fr] gap-x-4 gap-y-1 text-sm">
        {rows.map(([k, v]) => <div key={k} className="contents"><dt className="text-muted-foreground">{k}</dt><dd>{v}</dd></div>)}
      </dl>
      {warnings?.length > 0 && (
        <ul className="mt-2 space-y-0.5 text-xs text-warning">{warnings.map((w, i) => <li key={i}>⚠ {w}</li>)}</ul>
      )}
    </Section>
  )
}

function Answer({ a }) {
  const openTraceDialog = useKb((s) => s.openTraceDialog)
  return (
    <div className="space-y-2">
      <p className="whitespace-pre-wrap text-[15px] leading-relaxed">{a.answer}</p>
      {a.needs_clarification && <p className="text-sm text-warning">Clarify: {a.needs_clarification}</p>}
      <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
        <Badge>confidence {a.confidence}</Badge>
        {a.as_of && <Badge>as of {a.as_of}</Badge>}
        {a.first_attempt && <Badge variant="warning">second pass used</Badge>}
        <span>sources:</span>
        {a.cited_source_ids.length ? a.cited_source_ids.map((s) => <SourceLink key={s} id={s} />) : <span>none</span>}
        <span className="ml-auto font-mono">{a.model}</span>
        {a.trace_id && <Button variant="link" className="h-auto p-0 text-xs" onClick={() => openTraceDialog(a.trace_id)}>path taken →</Button>}
      </div>
    </div>
  )
}

function Grid({ cols, rows }) {
  return (
    <Table>
      <TableHeader><TableRow>{cols.map((c) => <TableHead key={c}>{c}</TableHead>)}</TableRow></TableHeader>
      <TableBody>
        {rows.map((r, i) => <TableRow key={i}>{r.map((v, j) => <TableCell key={j} className="align-top text-xs">{v}</TableCell>)}</TableRow>)}
      </TableBody>
    </Table>
  )
}

// What `retrieve` returned: the material an answer would be written from.
function Material({ m }) {
  const excluded = Object.entries(m.excluded_facts || {})
  return (
    <div className="space-y-4" data-testid="material">
      <Section title={`Matched things (${m.resolved.length} mentions)`}>
        <Grid cols={['mention', 'role', 'matched', 'score', 'why']}
          rows={m.resolved.flatMap((r) => (r.matches.length ? r.matches : [null]).map((x, i) => [
            i === 0 ? `${r.mention}${r.type && !r.mention.startsWith('(') ? ` (${r.type})` : ''}` : '', i === 0 ? r.role : '',
            x ? `${x.name}${x.possible ? ' (possible)' : ''}` : <span className="text-muted-foreground">no match</span>,
            x?.score ?? '', x?.how ?? ''])) } />
      </Section>
      <Section title={`Facts kept (${m.facts.length})`}
        right={excluded.length > 0 && <span className="text-xs text-muted-foreground">excluded: {excluded.map(([w, n]) => `${n} ${w}`).join(', ')}</span>}>
        {m.facts.length ? (
          <ul className="space-y-1 font-mono text-xs">
            {m.facts.map((f) => <li key={f.id} className="flex gap-2"><span className="min-w-0 flex-1">{f.fact.split(': ').slice(1).join(': ').split(' | ')[0]}</span>
              <span className="text-muted-foreground">{f.valid_from || '?'} → {f.valid_to || 'present'}</span><SourceLink id={f.source_id} /></li>)}
          </ul>) : <p className="text-sm text-muted-foreground">No facts matched the breakdown.</p>}
      </Section>
      {m.encounters.length > 0 && (
        <Section title={`Encounters (${m.encounters.length})`}>
          <ul className="space-y-1 text-sm">{m.encounters.map((e, i) => <li key={i}>{e.occurred_on}: {e.people.join(', ')}{e.context && ` @ ${e.context}`} <SourceLink id={e.source_id} /></li>)}</ul>
        </Section>
      )}
      <Section title={`Original-message passages (${m.passages.length})`}>
        <ul className="space-y-3">
          {m.passages.map((p, i) => (
            <li key={i} className="space-y-1">
              <div className="flex items-center gap-2 text-xs text-muted-foreground"><SourceLink id={p.source_id} /><span>{p.source}</span><Badge>rerank {p.rerank}</Badge></div>
              <p className="line-clamp-4 whitespace-pre-wrap text-xs">{p.text}</p>
            </li>
          ))}
        </ul>
      </Section>
    </div>
  )
}

export default function AskPage() {
  const { answer, answers, ask, loadAnswers, askMode, setAskMode, planText, setPlanText, runPlan, retrieved,
          querySchema, loadQuerySchema, searchMessages, setSearchMessages } = useKb()
  const busy = useKb((s) => s.busy.ask)
  const error = useKb((s) => s.errors.ask)
  const trace = useKb((s) => s.traces[s.traceFor.ask])
  const [question, setQuestion] = useState('')
  const [asOf, setAsOf] = useState('')
  useEffect(() => { loadAnswers(); loadQuerySchema() }, [loadAnswers, loadQuerySchema])
  const canAsk = question.trim().length > 3 && !busy
  const mode = MODES.find((m) => m.id === askMode)

  return (
    <div className="space-y-6">
      <section className="space-y-3">
        <div className="flex flex-wrap items-center gap-4">
          <h2 className="text-lg font-semibold">Ask your memory</h2>
          <Tabs value={askMode} onValueChange={setAskMode}>
            <TabsList>{MODES.map((m) => <TabsTrigger key={m.id} value={m.id}>{m.label}</TabsTrigger>)}</TabsList>
          </Tabs>
        </div>
        <p className="text-sm text-muted-foreground">{mode.help}</p>
        <div className="flex items-center gap-2">
          <Checkbox id="searchmsgs" checked={searchMessages} onCheckedChange={(v) => setSearchMessages(!!v)} />
          <Label htmlFor="searchmsgs" className="text-xs text-muted-foreground"
            title="Backup search of your original messages for things never stored as facts. No extra AI call.">
            Also search original messages (backup for facts not yet stored)
          </Label>
        </div>

        {askMode === 'question' ? (
          <div className="flex flex-wrap items-center gap-2">
            <Input value={question} onChange={(e) => setQuestion(e.target.value)}
              onKeyDown={(e) => e.key === 'Enter' && canAsk && ask(question, asOf)}
              placeholder="e.g. Where does Dev work?  ·  How is CPID calculated?" className="min-w-[300px] flex-1" />
            <Label htmlFor="asof" className="text-xs text-muted-foreground">as of</Label>
            <Input id="asof" type="date" value={asOf} onChange={(e) => setAsOf(e.target.value)} className="w-40"
              title="Answer as things stood on this date" />
            <Button onClick={() => ask(question, asOf)} disabled={!canAsk}>{busy ? 'Thinking…' : 'Ask'}</Button>
          </div>
        ) : (
          <div className="space-y-2">
            <div className="flex flex-wrap items-center gap-2">
              <Select value="" onValueChange={(i) => setPlanText(JSON.stringify(querySchema.examples[Number(i)], null, 2))}>
                <SelectTrigger className="w-80"><SelectValue placeholder="Start from an example…" /></SelectTrigger>
                <SelectContent>
                  {querySchema?.examples.map((e, i) => <SelectItem key={i} value={String(i)}>{e.question}</SelectItem>)}
                </SelectContent>
              </Select>
              {answer?.plan && (
                <Button variant="outline" size="sm" onClick={() => setPlanText(JSON.stringify(answer.plan, null, 2))}>
                  Use the last answer&apos;s breakdown
                </Button>
              )}
              <span className="text-xs text-muted-foreground">
                Format: mentions · ask (what, relation, attribute, target_type) · constraints (time, message_time, as_of,
                status, sources, domain) · answer_shape · expansions — see the <span className="font-mono">query_schema</span> tool.
              </span>
            </div>
            <Textarea value={planText} onChange={(e) => setPlanText(e.target.value)} rows={16} spellCheck={false}
              placeholder='{"question": "…", "mentions": [{"text": "Dev", "type": "person", "role": "subject"}], …}'
              className="font-mono text-xs" data-testid="plan-json" />
            <Button onClick={runPlan} disabled={busy || !planText.trim()}>
              {busy ? 'Working…' : askMode === 'retrieve' ? 'Retrieve material' : 'Answer from this breakdown'}
            </Button>
          </div>
        )}
      </section>

      <ErrorAlert error={error} />
      {answer && (
        <>
          <Section title={answer.question}><Answer a={answer} /></Section>
          <Reading plan={answer.plan} source={answer.plan_source} warnings={answer.plan_warnings} />
        </>
      )}
      {retrieved && (
        <>
          <Reading plan={retrieved.plan} source="client" warnings={retrieved.plan_warnings} />
          <Material m={retrieved} />
        </>
      )}
      {trace && (
        <section className="space-y-2">
          <h3 className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">Path taken {busy && '— live'}</h3>
          <TraceView trace={trace} />
        </section>
      )}

      {answers.length > 0 && (
        <section className="space-y-2">
          <h3 className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">Recent answers</h3>
          {answers.filter((a) => a.id !== answer?.id).map((a) => (
            <details key={a.id} className="rounded-lg border bg-card px-4 py-2">
              <summary className="cursor-pointer text-sm">
                {a.question} <span className="text-xs text-muted-foreground">· {a.created_at.slice(0, 16).replace('T', ' ')}</span>
              </summary>
              <div className="pt-3"><Answer a={a} /></div>
            </details>
          ))}
        </section>
      )}
    </div>
  )
}
