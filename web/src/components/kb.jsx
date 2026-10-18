// Shared building blocks for the pages (built on shadcn/ui).
import { useEffect, useState } from 'react'
import { AlertCircle } from 'lucide-react'
import { api } from '@/lib/api'
import { href } from '@/lib/route'
import { cn } from '@/lib/utils'
import { day, factDates, nice } from '@/lib/format'
import { Alert, AlertDescription } from '@/components/ui/alert'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Skeleton } from '@/components/ui/skeleton'

// An error from the API: its message, and the hint when the server gave one.
export function ErrorAlert({ error }) {
  if (!error) return null
  const message = typeof error === 'string' ? error : error.message
  return (
    <Alert variant="destructive">
      <AlertCircle className="h-4 w-4" />
      <AlertDescription className="whitespace-pre-wrap text-sm">
        {message}
        {error.hint && <span className="mt-1 block text-xs opacity-80">{error.hint}</span>}
      </AlertDescription>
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

export function Empty({ children }) {
  return <p className="text-sm text-muted-foreground">{children}</p>
}

const FLAG_VARIANT = {
  merge_candidate: 'warning',
  name_taken: 'warning',
  retraction: 'destructive',
  overrides_owner_fact: 'destructive',
  claim: 'outline',
  reminder: 'accent',
}

export function Flags({ flags = [] }) {
  return (
    <span className="flex flex-wrap gap-1">
      {flags.map((f) => <Badge key={f} variant={FLAG_VARIANT[f] || 'outline'}>{f.replaceAll('_', ' ')}</Badge>)}
    </span>
  )
}

export function Attrs({ attrs }) {
  const items = Object.entries(attrs || {})
  if (!items.length) return null
  return (
    <span className="text-xs text-muted-foreground">
      {items.map(([k, v]) => <span key={k} className="mr-2">{k}: <span className="text-foreground/80">{String(v)}</span></span>)}
    </span>
  )
}

// ---------------------------------------------------------------- memory pieces
// One fact as a sentence: "Dev Patel works at Acme (role: logistics) · since 2026-07".
export function FactLine({ link: l, names = {}, from }) {
  const a = names[l.from_id] || l.from_id?.slice(-6)
  const b = names[l.to_id] || l.to_id?.slice(-6)
  const dates = factDates(l)
  return (
    <span className={cn('break-words text-sm', l.status === 'retracted' && 'line-through opacity-60')}>
      <EntryRef id={l.from_id} name={a} plain={from === l.from_id} /> <span className="text-muted-foreground">{nice(l.type)}</span>{' '}
      <EntryRef id={l.to_id} name={b} plain={from === l.to_id} />
      {Object.keys(l.attributes || {}).length > 0 && <> <Attrs attrs={l.attributes} /></>}
      {dates && <span className="ml-1 text-xs text-muted-foreground">· {dates}</span>}
      {l.status === 'proposed' && <Badge variant="warning" className="ml-1.5">unconfirmed</Badge>}
    </span>
  )
}

export function EntryRef({ id, name, plain }) {
  if (plain || !id) return <span>{name}</span>
  return <a href={href('entry', id)} className="text-info hover:underline">{name}</a>
}

// A message with the quoted evidence highlighted (spans from get_proposal: {start, end}).
export function MessageText({ text, spans = [] }) {
  const parts = []
  let at = 0
  for (const s of [...spans].sort((x, y) => x.start - y.start)) {
    if (s.start < at) continue
    parts.push(text.slice(at, s.start))
    parts.push(<mark key={s.start} className="rounded bg-warning/25 px-0.5 text-foreground">{text.slice(s.start, s.end)}</mark>)
    at = s.end
  }
  parts.push(text.slice(at))
  return <pre className="whitespace-pre-wrap break-words font-sans text-sm leading-relaxed">{parts}</pre>
}

// A message as it came in, collapsible when long.
export function MessageCard({ source: s }) {
  const [open, setOpen] = useState(false)
  const long = s.text.length > 900
  return (
    <div className="rounded-md border p-3">
      <div className="mb-2 flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
        <Badge variant="outline">{s.channel}</Badge>
        <span>{day(s.received_at)}</span>
        <a href={href('message', s.id)} className="ml-auto text-info hover:underline">open message</a>
      </div>
      <div className={cn(long && !open && 'max-h-64 overflow-hidden [mask-image:linear-gradient(to_bottom,black_75%,transparent)]')}>
        <MessageText text={s.text} spans={s.evidence_spans} />
      </div>
      {long && <Button variant="link" size="sm" className="h-auto p-0 text-xs" onClick={() => setOpen(!open)}>{open ? 'show less' : 'show all'}</Button>}
    </div>
  )
}

// An entry in brief: type, names, details and its current facts (loaded by id).
export function EntryCard({ id, label }) {
  const [node, setNode] = useState(null)
  const [error, setError] = useState(null)
  useEffect(() => {
    let live = true
    setNode(null)
    api.node(id).then((n) => live && setNode(n), (e) => live && setError(e))
    return () => { live = false }
  }, [id])
  if (error) return <ErrorAlert error={error} />
  if (!node) return <Loading lines={4} />
  const e = node.entity
  const details = { ...e.free_attributes, ...e.attributes }
  return (
    <div className="space-y-2 rounded-md border p-3">
      {label && <div className="text-xs uppercase tracking-wide text-muted-foreground">{label}</div>}
      <div className="break-words">
        <a href={href('entry', e.id)} className="font-medium text-info hover:underline">{e.name}</a>
        <Badge variant="outline" className="ml-2">{nice(e.type)}</Badge>
      </div>
      {e.aliases?.length > 0 && <div className="text-xs text-muted-foreground">also: {e.aliases.join(', ')}</div>}
      {Object.keys(details).length > 0 && (
        <dl className="space-y-0.5 text-xs">
          {Object.entries(details).map(([k, v]) => (
            <div key={k} className="flex gap-2"><dt className="shrink-0 text-muted-foreground">{nice(k)}</dt><dd className="break-words">{String(v)}</dd></div>
          ))}
        </dl>
      )}
      <ul className="space-y-0.5">
        {e.links.slice(0, 8).map((l) => <li key={l.id}><FactLine link={l} names={node.names} from={e.id} /></li>)}
        {e.links.length > 8 && <li className="text-xs text-muted-foreground">… {e.links.length - 8} more</li>}
        {!e.links.length && <li className="text-xs text-muted-foreground">no current facts</li>}
      </ul>
    </div>
  )
}

// A search snippet: the server escapes the text and marks matches with <b>…</b>; only those are turned into bold.
const ENTITIES = { '&amp;': '&', '&lt;': '<', '&gt;': '>', '&quot;': '"', '&#x27;': "'", '&#39;': "'" }
const unescape = (s) => s.replace(/&(amp|lt|gt|quot|#x27|#39);/g, (m) => ENTITIES[m])
export function Snippet({ html }) {
  return (
    <span>
      {String(html || '').split(/(<b>.*?<\/b>)/g).map((part, i) => part.startsWith('<b>')
        ? <b key={i} className="font-semibold text-foreground">{unescape(part.slice(3, -4))}</b>
        : <span key={i}>{unescape(part)}</span>)}
    </span>
  )
}
