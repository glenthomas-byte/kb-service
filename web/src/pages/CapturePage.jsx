import { useState } from 'react'
import { useKb } from '@/store/kb'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { Textarea } from '@/components/ui/textarea'
import { ErrorAlert, Loading, ProposalView, Section } from '@/components/kb'

export default function CapturePage() {
  const { captured, capture } = useKb()
  const busy = useKb((s) => s.busy.capture)
  const error = useKb((s) => s.errors.capture)
  const [text, setText] = useState('')
  const [domain, setDomain] = useState('personal')

  async function submit() {
    if (await capture(text, domain)) setText('')
  }

  return (
    <div className="space-y-6">
      <section className="space-y-3">
        <h2 className="text-lg font-semibold">Capture a note</h2>
        <p className="text-sm text-muted-foreground">
          Write anything worth remembering. The system decides whether it holds facts, extracts them, and shows
          what it learned. In <span className="font-mono">auto</span> mode facts are stored straight away — reject below to undo.
        </p>
        <Textarea value={text} onChange={(e) => setText(e.target.value)} rows={6}
          placeholder="e.g. Had coffee with Priya today — she starts at Globex on 1 November as head of procurement." />
        <div className="flex items-center gap-2">
          <Select value={domain} onValueChange={setDomain}>
            <SelectTrigger className="w-36"><SelectValue /></SelectTrigger>
            <SelectContent>
              <SelectItem value="personal">Personal</SelectItem>
              <SelectItem value="business">Business</SelectItem>
            </SelectContent>
          </Select>
          <Button onClick={submit} disabled={busy || text.trim().length < 3}>{busy ? 'Reading…' : 'Capture'}</Button>
        </div>
      </section>

      <ErrorAlert error={error} />
      {busy && <Section title="Triage, then extraction (20–60 s on the free tier)"><Loading lines={4} /></Section>}

      {captured && (
        captured.duplicate ? (
          <Section title="Already stored">
            <p className="text-sm">This exact text was captured before ({captured.source_id}).</p>
          </Section>
        ) : !captured.proposal ? (
          <Section title="Nothing to remember">
            <p className="text-sm">Triage classed this as <Badge>{captured.triage?.kind}</Badge> and archived it without extracting facts.</p>
            {captured.triage?.reason && <p className="mt-1 text-xs text-muted-foreground">{captured.triage.reason}</p>}
          </Section>
        ) : (
          <div className="space-y-2">
            <h3 className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">What was learned</h3>
            <ProposalView proposal={captured.proposal} />
          </div>
        )
      )}
    </div>
  )
}
