// Shared building blocks for the kb-proto pages (built on shadcn/ui).
import { useState } from 'react'
import { AlertCircle } from 'lucide-react'
import { useKb } from '@/store/kb'
import { cn } from '@/lib/utils'
import { Alert, AlertDescription } from '@/components/ui/alert'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Checkbox } from '@/components/ui/checkbox'
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { ScrollArea } from '@/components/ui/scroll-area'
import { Skeleton } from '@/components/ui/skeleton'

export function ErrorAlert({ error }) {
  if (!error) return null
  return (
    <Alert variant="destructive">
      <AlertCircle className="h-4 w-4" />
      <AlertDescription className="whitespace-pre-wrap font-mono text-xs">{error}</AlertDescription>
    </Alert>
  )
}

export function Section({ title, right, children, className }) {
  return (
    <Card className={className}>
      {title && (
        <CardHeader className="flex-row items-center gap-3 space-y-0 border-b px-4 py-2.5">
          <CardTitle className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">{title}</CardTitle>
          <div className="ml-auto">{right}</div>
        </CardHeader>
      )}
      <CardContent className="p-4">{children}</CardContent>
    </Card>
  )
}

export function Loading({ lines = 3 }) {
  return <div className="space-y-2">{Array.from({ length: lines }, (_, i) => <Skeleton key={i} className="h-5 w-full" />)}</div>
}

const FLAG_VARIANT = {
  merge_candidate: 'warning',
  retraction: 'destructive',
  very_low_confidence: 'destructive',
  invalidation: 'warning',
  low_confidence: 'warning',
}

export function Flags({ flags }) {
  return (
    <span className="flex flex-wrap gap-1">
      {flags.map((f) => <Badge key={f} variant={FLAG_VARIANT[f] || 'outline'}>{f}</Badge>)}
    </span>
  )
}

export function SourceLink({ id }) {
  const openSource = useKb((s) => s.openSource)
  return (
    <Button variant="link" className="h-auto p-0 font-mono text-xs text-info" onClick={() => openSource(id)}>{id}</Button>
  )
}

export function EntityLink({ id, name }) {
  const openEntity = useKb((s) => s.openEntity)
  if (!id) return <span>{name}</span>
  return (
    <Button variant="link" className="h-auto p-0 text-sm text-info" onClick={() => openEntity(id)}>{name}</Button>
  )
}

export function Attrs({ attrs }) {
  const items = Object.entries(attrs || {})
  if (!items.length) return null
  return (
    <span className="text-xs text-muted-foreground">
      {items.map(([k, v]) => <span key={k} className="mr-2">{k}=<span className="text-foreground/80">{String(v)}</span></span>)}
    </span>
  )
}

// The original message behind a cited source id.
export function SourceDialog() {
  const id = useKb((s) => s.sourceId)
  const src = useKb((s) => (id ? s.sources[id] : null))
  const error = useKb((s) => s.errors.source)
  const close = useKb((s) => s.closeSource)
  return (
    <Dialog open={!!id} onOpenChange={(open) => !open && close()}>
      <DialogContent className="max-w-3xl">
        <DialogHeader>
          <DialogTitle className="font-mono text-base text-info">{id}</DialogTitle>
          <DialogDescription>
            {src ? `${src.title ? src.title + ' · ' : ''}${src.domain_truth} · ${src.channel} · received ${src.received_at?.slice(0, 10)} · ${src.tier}` : ' '}
          </DialogDescription>
        </DialogHeader>
        <ErrorAlert error={!src && error} />
        <ScrollArea viewportClassName="max-h-[65vh]">
          {src ? <pre className="whitespace-pre-wrap pr-3 font-sans text-sm">{src.text}</pre> : !error && <Loading />}
        </ScrollArea>
      </DialogContent>
    </Dialog>
  )
}

function Removable({ removable, checked, onChange, children }) {
  return (
    <li className="flex gap-2.5 text-sm">
      {removable
        ? <Checkbox checked={checked} onCheckedChange={onChange} title="Remove this item"
            className="mt-0.5 border-destructive data-[state=checked]:bg-destructive" />
        : <span className="w-4 shrink-0" />}
      <div className={cn('min-w-0', checked && 'line-through opacity-50')}>{children}</div>
    </li>
  )
}

// Full proposal with review controls.
export function ProposalView({ proposal: p }) {
  const decide = useKb((s) => s.decide)
  const busy = useKb((s) => s.busy.decide)
  const error = useKb((s) => s.errors.decide)
  const openTraceDialog = useKb((s) => s.openTraceDialog)
  // which items are ticked for removal — UI-only, reset when another proposal is shown
  const empty = { id: p.id, links: [], entities: [], invalidations: [] }
  const [drop, setDrop] = useState(empty)
  const [note, setNote] = useState('')
  const sel = drop.id === p.id ? drop : empty
  const toggle = (key, v) => setDrop({ ...sel, [key]: sel[key].includes(v) ? sel[key].filter((x) => x !== v) : [...sel[key], v] })
  const removals = sel.links.length + sel.entities.length + sel.invalidations.length

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-mono text-sm">{p.id}</span>
        <Badge variant={p.decision ? 'success' : 'outline'}>{p.decision ? `decided: ${p.decision}` : `status: ${p.status}`}</Badge>
        {p.needs_review_b && <Badge variant="accent">needs review (option B)</Badge>}
        {p.would_auto_confirm && <Badge variant="success">would auto-confirm</Badge>}
        <Flags flags={p.flags} />
        {p.trace_id && (
          <Button variant="link" className="ml-auto h-auto p-0 text-xs" onClick={() => openTraceDialog(p.trace_id)}>path taken →</Button>
        )}
      </div>

      <Section title="Original message" right={<SourceLink id={p.source.id} />}>
        <div className="mb-2 text-xs text-muted-foreground">
          {p.source.title ? `${p.source.title} · ` : ''}{p.source.domain} · {p.source.channel} · received {p.source.received_at.slice(0, 10)}
        </div>
        <ScrollArea viewportClassName="max-h-64">
          <pre className="whitespace-pre-wrap pr-3 font-sans text-sm">{p.source.text}</pre>
        </ScrollArea>
      </Section>

      {p.no_facts_reason && <p className="text-sm text-muted-foreground">No facts: {p.no_facts_reason}</p>}

      {p.entities.length > 0 && (
        <Section title={`Things (${p.entities.length})`}>
          <ul className="space-y-2">
            {p.entities.map((e) => (
              <Removable key={e.ref} removable={e.decision !== 'match'} checked={sel.entities.includes(e.ref)}
                onChange={() => toggle('entities', e.ref)}>
                <div className="flex flex-wrap items-center gap-2">
                  <EntityLink id={e.existing_id} name={e.name} />
                  <span className="text-xs text-muted-foreground">{e.type}</span>
                  <Badge variant={e.decision === 'match' ? 'outline' : 'info'}>{e.decision === 'match' ? 'existing' : e.decision}</Badge>
                  <Attrs attrs={e.attributes} />
                </div>
                {e.possible_same_as?.length > 0 && (
                  <div className="text-xs text-warning">
                    possibly the same as {e.possible_same_as.map((x) => x.name).join(', ')} — {e.same_as_reason}
                  </div>
                )}
              </Removable>
            ))}
          </ul>
        </Section>
      )}

      {p.links.length > 0 && (
        <Section title={`Facts (${p.links.length})`}>
          <ul className="space-y-3">
            {p.links.map((l) => (
              <Removable key={l.index} removable checked={sel.links.includes(l.index)} onChange={() => toggle('links', l.index)}>
                <div className="font-mono text-[13px]">{l.fact}</div>
                <div className="flex flex-wrap gap-3 text-xs text-muted-foreground">
                  <span>{l.valid_from || '?'} → {l.valid_to || 'present'}</span>
                  <span>confidence {l.confidence}</span>
                  <Attrs attrs={l.attributes} />
                </div>
                {l.evidence && <div className="mt-0.5 text-xs italic text-muted-foreground">“{l.evidence}”</div>}
              </Removable>
            ))}
          </ul>
        </Section>
      )}

      {p.invalidations.length > 0 && (
        <Section title={`Changes to existing facts (${p.invalidations.length})`}>
          <ul className="space-y-3">
            {p.invalidations.map((x) => (
              <Removable key={x.index} removable checked={sel.invalidations.includes(x.index)}
                onChange={() => toggle('invalidations', x.index)}>
                <Badge variant={x.action === 'retract' ? 'destructive' : 'warning'}>
                  {x.action === 'retract' ? 'never true' : `ended ${x.at || ''}`}
                </Badge>{' '}
                <span className="font-mono text-xs">{x.link}</span>
                <div className="text-xs text-muted-foreground">{x.reason}</div>
              </Removable>
            ))}
          </ul>
        </Section>
      )}

      {p.events.length > 0 && (
        <Section title={`Encounters (${p.events.length})`}>
          <ul className="space-y-1 text-sm">
            {p.events.map((ev, i) => (
              <li key={i}>{ev.occurred_on}: {ev.people.join(', ')}
                {ev.context_name && <span className="text-muted-foreground"> @ {ev.context_name}</span>}</li>
            ))}
          </ul>
        </Section>
      )}

      {(p.dropped?.length > 0 || p.warnings?.length > 0) && (
        <details className="text-xs text-muted-foreground">
          <summary className="cursor-pointer">
            Removed automatically / warnings ({(p.dropped?.length || 0) + (p.warnings?.length || 0)})
          </summary>
          <ul className="mt-2 space-y-1 font-mono">
            {[...(p.dropped || []), ...(p.warnings || [])].map((d, i) =>
              <li key={i}>{typeof d === 'string' ? d : `${d.entity || d.type || ''} — ${d.why || JSON.stringify(d)}`}</li>)}
          </ul>
        </details>
      )}

      <Card>
        <CardContent className="space-y-3 p-4">
          <p className="text-xs text-muted-foreground">
            Tick items above to remove them, then <b className="text-foreground">Accept with removals</b>.
            Reject undoes everything this message added.
          </p>
          <Input value={note} onChange={(e) => setNote(e.target.value)} placeholder="Note (optional)" />
          <div className="flex flex-wrap gap-2">
            <Button variant="success" disabled={busy || removals > 0}
              onClick={() => decide('accept', p.id, { note: note || null })}>Accept</Button>
            <Button disabled={busy || removals === 0}
              onClick={() => decide('edit', p.id, {
                note: note || null,
                drop: { drop_links: sel.links, drop_entities: sel.entities, drop_invalidations: sel.invalidations },
              })}>
              {removals ? `Accept with ${removals} removal${removals === 1 ? '' : 's'}` : 'Accept with removals'}
            </Button>
            <Button variant="outline" disabled={busy}
              className="border-destructive/50 text-destructive hover:bg-destructive/10 hover:text-destructive"
              onClick={() => decide('reject', p.id, { note: note || null })}>Reject</Button>
          </div>
          <ErrorAlert error={error} />
        </CardContent>
      </Card>
    </div>
  )
}
