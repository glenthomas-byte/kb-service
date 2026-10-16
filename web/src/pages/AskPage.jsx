import { useEffect, useState } from 'react'
import { api } from '@/lib/api'
import { Badge, Button, ErrorBox, Input, Panel, SourceLink } from '@/components/kb'

function Answer({ a }) {
  return (
    <div className="space-y-2">
      <p className="whitespace-pre-wrap text-[15px] leading-relaxed text-neutral-100">{a.answer}</p>
      {a.needs_clarification && <p className="text-sm text-amber-300">Clarify: {a.needs_clarification}</p>}
      <div className="flex flex-wrap items-center gap-2 text-xs text-neutral-500">
        <Badge>confidence {a.confidence}</Badge>
        {a.as_of && <Badge>as of {a.as_of}</Badge>}
        {a.first_attempt && <Badge tone="border-amber-800 text-amber-300">second pass used</Badge>}
        <span>sources:</span>
        {a.cited_source_ids.length ? a.cited_source_ids.map((s) => <SourceLink key={s} id={s} />) : <span>none</span>}
        <span className="ml-auto font-mono">{a.model}</span>
      </div>
    </div>
  )
}

export default function AskPage() {
  const [question, setQuestion] = useState('')
  const [asOf, setAsOf] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(null)
  const [current, setCurrent] = useState(null)
  const [history, setHistory] = useState([])

  const loadHistory = () => api.answers(15).then(setHistory).catch(() => {})
  useEffect(() => { loadHistory() }, [])

  async function ask() {
    setBusy(true); setError(null); setCurrent(null)
    try { setCurrent(await api.ask(question, asOf)); loadHistory() }
    catch (e) { setError(e.message) } finally { setBusy(false) }
  }

  return (
    <div className="space-y-6">
      <section className="space-y-3">
        <h2 className="text-lg font-semibold">Ask your memory</h2>
        <p className="text-sm text-neutral-400">
          Answers come from stored facts first, then from your original messages. Every answer cites its sources.
        </p>
        <div className="flex flex-wrap gap-2">
          <Input value={question} onChange={(e) => setQuestion(e.target.value)}
            onKeyDown={(e) => e.key === 'Enter' && question.trim().length > 3 && !busy && ask()}
            placeholder="e.g. Where does Dev work?  ·  How is CPID calculated?" className="min-w-[300px] flex-1" />
          <label className="flex items-center gap-2 text-xs text-neutral-500" title="Answer as things stood on this date">
            as of
            <Input type="date" value={asOf} onChange={(e) => setAsOf(e.target.value)} className="py-1.5" />
          </label>
          <Button variant="primary" onClick={ask} disabled={busy || question.trim().length < 4}>
            {busy ? 'Thinking…' : 'Ask'}
          </Button>
        </div>
      </section>

      <ErrorBox error={error} />
      {busy && <p className="text-sm text-neutral-500">Searching facts and messages, then asking the model (10–40 s on the free tier)…</p>}
      {current && <Panel title={current.question}><Answer a={current} /></Panel>}

      {history.length > 0 && (
        <section className="space-y-2">
          <h3 className="text-xs font-semibold uppercase tracking-wide text-neutral-500">Recent answers</h3>
          {history.filter((a) => a.id !== current?.id).map((a) => (
            <details key={a.id} className="rounded-lg border border-neutral-800 bg-neutral-900/30 px-4 py-2">
              <summary className="cursor-pointer text-sm text-neutral-300">
                {a.question} <span className="text-xs text-neutral-600">· {a.created_at.slice(0, 16).replace('T', ' ')}</span>
              </summary>
              <div className="pt-3"><Answer a={a} /></div>
            </details>
          ))}
        </section>
      )}
    </div>
  )
}
