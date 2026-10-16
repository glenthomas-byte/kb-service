import { useState } from 'react'
import { api } from '@/lib/api'
import { Badge, Button, ErrorBox, Panel, ProposalView } from '@/components/kb'

export default function CapturePage({ onChanged }) {
  const [text, setText] = useState('')
  const [domain, setDomain] = useState('personal')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(null)
  const [result, setResult] = useState(null)

  async function capture() {
    setBusy(true); setError(null); setResult(null)
    try { setResult(await api.capture(text, domain)); setText(''); onChanged?.() }
    catch (e) { setError(e.message) } finally { setBusy(false) }
  }

  return (
    <div className="space-y-6">
      <section className="space-y-3">
        <h2 className="text-lg font-semibold">Capture a note</h2>
        <p className="text-sm text-neutral-400">
          Write anything worth remembering. The system decides whether it holds facts, extracts them, and shows
          what it learned. In <span className="font-mono">auto</span> mode facts are stored straight away — reject below to undo.
        </p>
        <textarea value={text} onChange={(e) => setText(e.target.value)} rows={6}
          placeholder="e.g. Had coffee with Priya today — she starts at Globex on 1 November as head of procurement."
          className="w-full rounded-md border border-neutral-800 bg-neutral-900 px-3 py-2 text-sm outline-none focus:border-fuchsia-600" />
        <div className="flex items-center gap-2">
          <select value={domain} onChange={(e) => setDomain(e.target.value)}
            className="rounded-md border border-neutral-800 bg-neutral-900 px-2 py-1.5 text-sm">
            <option value="personal">Personal</option>
            <option value="business">Business</option>
          </select>
          <Button variant="primary" onClick={capture} disabled={busy || text.trim().length < 3}>
            {busy ? 'Reading…' : 'Capture'}
          </Button>
          {busy && <span className="text-sm text-neutral-500">Triage, then extraction (20–60 s on the free tier)…</span>}
        </div>
      </section>

      <ErrorBox error={error} />

      {result && (
        result.duplicate ? (
          <Panel title="Already stored"><p className="text-sm text-neutral-300">This exact text was captured before ({result.source_id}).</p></Panel>
        ) : !result.proposal ? (
          <Panel title="Nothing to remember">
            <p className="text-sm text-neutral-300">Triage classed this as <Badge>{result.triage?.kind}</Badge> and archived it without extracting facts.</p>
            {result.triage?.reason && <p className="mt-1 text-xs text-neutral-500">{result.triage.reason}</p>}
          </Panel>
        ) : (
          <div className="space-y-2">
            <h3 className="text-xs font-semibold uppercase tracking-wide text-neutral-500">What was learned</h3>
            <ProposalView proposal={result.proposal}
              onDecided={(p) => { setResult({ ...result, proposal: p }); onChanged?.() }} />
          </div>
        )
      )}
    </div>
  )
}
