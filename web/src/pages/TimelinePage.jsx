// Timeline (plan 11.1): what happened, is planned or recurs in a period, for everyone or one entry (`timeline`).
// A planned event whose day has passed is marked "not confirmed"; schedule dates are "scheduled". Events can be
// marked happened / cancelled (a quick fix, D-037 item 2).
import { useEffect, useState } from 'react'
import { useKb } from '@/store/kb'
import { api } from '@/lib/api'
import * as F from '@/lib/fixes'
import { nice } from '@/lib/format'
import { href } from '@/lib/route'
import { useFix } from '@/lib/useFix'
import { cn } from '@/lib/utils'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Empty, ErrorAlert, Loading, Section } from '@/components/kb'

const iso = (d) => d.toISOString().slice(0, 10)
const shift = (days) => iso(new Date(Date.now() + days * 864e5))
const RANGES = [
  ['around now', () => [shift(-90), shift(90)]],
  ['past year', () => [shift(-365), shift(0)]],
  ['coming months', () => [shift(0), shift(180)]],
  ['this year', () => { const y = new Date().getFullYear(); return [`${y}-01-01`, `${y}-12-31`] }],
]
const STATUS = { happened: 'outline', planned: 'info', scheduled: 'secondary', cancelled: 'destructive' }

const monthOf = (d) => new Date(`${d.slice(0, 7)}-01T00:00:00`).toLocaleString(undefined, { month: 'long', year: 'numeric' })

const BTN = 'h-6 px-1.5 text-xs text-muted-foreground hover:text-foreground'

function Item({ it, onFix, busy }) {
  const ev = { id: it.event_id, title: it.title, kind: it.kind, occurred_on: it.date }
  const due = it.date <= iso(new Date())                  // only something whose day has come can have happened
  return (
    <li className="flex flex-wrap items-baseline gap-x-2 py-1.5 text-sm" data-testid="tl-item">
      <span className="w-24 shrink-0 font-mono text-xs text-muted-foreground">{it.date}{it.at && ` ${it.at}`}</span>
      <span className={cn(it.status === 'cancelled' && 'line-through opacity-70')}>{it.title || nice(it.kind)}</span>
      {it.title && <span className="text-xs text-muted-foreground">{nice(it.kind)}</span>}
      <Badge variant={STATUS[it.status] || 'outline'}>{it.status}</Badge>
      {it.past_plan && <Badge variant="warning" title="It was planned and its day has passed; nobody said it happened">not confirmed</Badge>}
      <span className="min-w-0 text-xs text-muted-foreground">
        {[it.people?.join(', '), it.place && `at ${it.place}`, it.context].filter(Boolean).join(' · ')}
      </span>
      <span className="ml-auto flex gap-0.5">
        {it.event_id && it.status !== 'happened' && due && (
          <Button variant="ghost" size="sm" className={BTN} disabled={busy} data-testid="tl-happened"
            onClick={() => onFix(F.eventStatus(ev, 'happened'))}>happened</Button>
        )}
        {it.event_id && it.status !== 'cancelled' && (
          <Button variant="ghost" size="sm" className={BTN} disabled={busy}
            onClick={() => onFix(F.eventStatus(ev, 'cancelled'))}>{it.status === 'planned' ? 'cancelled' : "didn't happen"}</Button>
        )}
        {it.source_id && <a href={href('message', it.source_id)} className="px-1.5 text-xs text-info hover:underline">message</a>}
      </span>
    </li>
  )
}

export default function TimelinePage() {
  const changed = useKb((s) => s.changed)
  const [[since, until], setRange] = useState(RANGES[0][1])
  const [who, setWho] = useState('')
  const [entity, setEntity] = useState('')
  const [kind, setKind] = useState(null)
  const [out, setOut] = useState(null)
  const [error, setError] = useState(null)
  const [tick, setTick] = useState(0)
  const [busy, apply] = useFix(null, () => setTick((t) => t + 1))

  useEffect(() => {
    let live = true
    setError(null)
    api.timeline({ since, until, entity: entity || null, kinds: kind || null })
      .then((r) => live && setOut(r), (e) => live && setError(e))
    return () => { live = false }
  }, [since, until, entity, kind, changed, tick])

  const months = []
  for (const it of out?.items || []) {
    const m = it.date.slice(0, 7)
    if (!months.length || months[months.length - 1][0] !== m) months.push([m, []])
    months[months.length - 1][1].push(it)
  }
  return (
    <div className="mx-auto max-w-5xl space-y-4">
      <div className="flex flex-wrap items-end gap-2">
        {RANGES.map(([label, f]) => (
          <Button key={label} size="sm" variant={f().join() === [since, until].join() ? 'default' : 'secondary'}
            onClick={() => setRange(f())}>{label}</Button>
        ))}
        <Input type="date" className="h-8 w-36" value={since} onChange={(e) => setRange([e.target.value, until])} aria-label="from" />
        <Input type="date" className="h-8 w-36" value={until} onChange={(e) => setRange([since, e.target.value])} aria-label="to" />
        <form className="flex gap-1" onSubmit={(e) => { e.preventDefault(); setEntity(who.trim()) }}>
          <Input className="h-8 w-44" placeholder="for someone (name)" value={who} onChange={(e) => setWho(e.target.value)} data-testid="tl-who" />
          {entity && <Button size="sm" variant="ghost" type="button" onClick={() => { setWho(''); setEntity('') }}>everyone</Button>}
        </form>
      </div>
      <ErrorAlert error={error} />
      {!out ? <Loading lines={8} /> : (
        <>
          <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-sm text-muted-foreground">
            <span>Happened: {Object.entries(out.counts).map(([k, n]) => (
              <button key={k} onClick={() => setKind(kind === k ? null : k)}
                className={cn('mr-2', kind === k ? 'text-foreground underline' : 'hover:text-foreground')}>{nice(k)} {n}</button>
            ))}{!Object.keys(out.counts).length && 'nothing'}</span>
            {out.last_happened && <span>last {out.last_happened}</span>}
            {out.next_planned && <span>next planned {out.next_planned}</span>}
          </div>
          {out.notes?.map((n, i) => <p key={i} className="text-xs text-muted-foreground">{n}</p>)}
          {months.map(([m, items]) => (
            <Section key={m} title={monthOf(m)}>
              <ul className="divide-y divide-border/60">
                {items.map((it, i) => <Item key={`${it.event_id || it.series_id}-${it.date}-${i}`} it={it} onFix={apply} busy={busy} />)}
              </ul>
            </Section>
          ))}
          {!out.items.length && <Empty>Nothing in this period.</Empty>}
        </>
      )}
    </div>
  )
}
