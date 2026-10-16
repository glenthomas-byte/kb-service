import { useEffect, useState } from 'react'
import { useKb } from '@/store/kb'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { ErrorAlert, Section, SourceLink } from '@/components/kb'
import TraceView from '@/components/TraceView'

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

export default function AskPage() {
  const { answer, answers, ask, loadAnswers } = useKb()
  const busy = useKb((s) => s.busy.ask)
  const error = useKb((s) => s.errors.ask)
  const trace = useKb((s) => s.traces[s.traceFor.ask])
  const [question, setQuestion] = useState('')
  const [asOf, setAsOf] = useState('')
  useEffect(() => { loadAnswers() }, [loadAnswers])
  const canAsk = question.trim().length > 3 && !busy

  return (
    <div className="space-y-6">
      <section className="space-y-3">
        <h2 className="text-lg font-semibold">Ask your memory</h2>
        <p className="text-sm text-muted-foreground">
          Answers come from stored facts first, then from your original messages. Every answer cites its sources.
        </p>
        <div className="flex flex-wrap items-center gap-2">
          <Input value={question} onChange={(e) => setQuestion(e.target.value)}
            onKeyDown={(e) => e.key === 'Enter' && canAsk && ask(question, asOf)}
            placeholder="e.g. Where does Dev work?  ·  How is CPID calculated?" className="min-w-[300px] flex-1" />
          <Label htmlFor="asof" className="text-xs text-muted-foreground">as of</Label>
          <Input id="asof" type="date" value={asOf} onChange={(e) => setAsOf(e.target.value)} className="w-40"
            title="Answer as things stood on this date" />
          <Button onClick={() => ask(question, asOf)} disabled={!canAsk}>{busy ? 'Thinking…' : 'Ask'}</Button>
        </div>
      </section>

      <ErrorAlert error={error} />
      {answer && <Section title={answer.question}><Answer a={answer} /></Section>}
      {trace && (
        <section className="space-y-2">
          <h3 className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">
            Path taken {busy && '— live'}
          </h3>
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
