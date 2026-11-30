// One entry (plan 11.1, 11.2): details (unconfirmed ones marked), facts current / planned / ended / withdrawn with
// dates and where each came from, events, messages that mention it — and the quick fixes, built without AI
// (D-037 item 2). Address: #/entry/<id>.
import { useCallback, useEffect, useState } from 'react'
import { useKb } from '@/store/kb'
import { api } from '@/lib/api'
import { day, nice } from '@/lib/format'
import * as F from '@/lib/fixes'
import { href, navigate, useRoute } from '@/lib/route'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Empty, FactLine, Loading, Section } from '@/components/kb'
import { EntryPicker, FixDialog } from '@/components/fixes'
import { RemoveButton, RemovedOrError } from '@/components/remove'
import { useFix } from '@/lib/useFix'

const today = () => new Date().toISOString().slice(0, 10)
const before = (partial, d) => partial && partial < d.slice(0, partial.length)     // partial dates compare by prefix
const after = (partial, d) => partial && partial > d.slice(0, partial.length)

function stateOf(l) {
  const d = today()
  if (l.status === 'retracted') return 'withdrawn'
  if (after(l.valid_from, d)) return 'planned'
  if (before(l.valid_to, d) || (l.ended_by && !after(l.ended_by, d))) return 'ended'
  return 'current'
}
const GROUPS = [['current', 'Current'], ['planned', 'Planned'], ['ended', 'Ended'], ['withdrawn', 'Withdrawn (never true)']]

let schemaCache = null
const loadSchema = () => (schemaCache ||= api.schema())

function Small({ children, ...props }) {
  return <Button variant="ghost" size="sm" className="h-6 px-1.5 text-xs text-muted-foreground hover:text-foreground" {...props}>{children}</Button>
}

// ---------------------------------------------------------------- facts
function Fact({ l, node, onFix }) {
  const [open, setOpen] = useState(false)
  const st = stateOf(l)
  return (
    <li className="py-1.5" data-testid="fact">
      <div className="flex flex-wrap items-baseline gap-x-1">
        <FactLine link={l} names={node.names} from={node.entity.id} />
        <span className="ml-auto flex flex-wrap gap-0.5">
          {l.status === 'proposed' && <Small onClick={() => onFix('confirm', l)} data-testid="fact-confirm">confirm</Small>}
          {st !== 'withdrawn' && <Small onClick={() => onFix('never', l)} data-testid="fact-never">never true</Small>}
          {st === 'current' && <Small onClick={() => onFix('ended', l)} data-testid="fact-ended">it ended…</Small>}
          {st !== 'withdrawn' && <Small onClick={() => onFix('dates', l)}>dates…</Small>}
          <Small onClick={() => setOpen(!open)}>{open ? 'hide sources' : `sources (${l.provenance.length})`}</Small>
        </span>
      </div>
      {open && (
        <ul className="mt-1 space-y-1 border-l pl-3 text-xs text-muted-foreground">
          {l.provenance.map((p, i) => (
            <li key={i}>
              {p.evidence ? <>“{p.evidence}”</> : <i>{p.recorded_by}</i>}{' '}
              · {day(p.recorded_at)} · {p.recorded_by}
              {p.source_id && <> · <a href={href('message', p.source_id)} className="text-info hover:underline">message</a></>}
            </li>
          ))}
        </ul>
      )}
    </li>
  )
}

// ---------------------------------------------------------------- details
function Details({ e, onFix }) {
  const details = { ...e.free_attributes, ...e.attributes }
  const claims = e.claims || {}
  const keys = [...new Set([...Object.keys(details), ...Object.keys(claims)])].filter((k) => !k.startsWith('_'))
  if (!keys.length) return <Empty>No details yet.</Empty>
  return (
    <dl className="divide-y divide-border/60">
      {keys.map((k) => (
        <div key={k} className="flex flex-wrap items-baseline gap-x-3 py-1.5" data-testid="detail">
          <dt className="w-full shrink-0 text-sm text-muted-foreground sm:w-36">{nice(k)}</dt>
          <dd className="min-w-0 flex-1 space-y-0.5 text-sm">
            {k in details && <div className="break-words">{String(details[k])}</div>}
            {(claims[k] || []).map((c, i) => (
              <div key={i} className="flex flex-wrap items-baseline gap-1">
                <span className="break-words">{String(c.value)}</span>
                <Badge variant="warning">unconfirmed</Badge>
                <Small onClick={() => onFix('confirmDetail', { key: k, value: c.value })}>confirm</Small>
              </div>
            ))}
          </dd>
          <span className="flex gap-0.5">
            <Small onClick={() => onFix('edit', { key: k, value: details[k] ?? claims[k]?.[0]?.value })} data-testid="detail-edit">edit</Small>
            {k in details && <Small onClick={() => onFix('remove', { key: k, value: details[k] })} data-testid="detail-remove">remove</Small>}
          </span>
        </div>
      ))}
    </dl>
  )
}

// ---------------------------------------------------------------- events and messages
function Events({ node, onFix }) {
  const evs = node.recent_events.filter((ev) => ev.status !== 'withdrawn')
  if (!evs.length) return <Empty>No events.</Empty>
  return (
    <ul className="divide-y divide-border/60">
      {evs.map((ev) => (
        <li key={ev.id} className="flex flex-wrap items-baseline gap-x-2 py-1.5 text-sm" data-testid="event">
          <span className="font-mono text-xs text-muted-foreground">{ev.occurred_on}{ev.at && ` ${ev.at}`}</span>
          <span>{ev.title || nice(ev.kind)}</span>
          <Badge variant={ev.status === 'happened' ? 'outline' : ev.status === 'planned' ? 'info' : 'destructive'}>{ev.status}</Badge>
          <span className="text-xs text-muted-foreground">
            {ev.participants.filter((p) => p !== node.entity.id).map((p) => node.names[p] || '…').join(', ')}
          </span>
          <span className="ml-auto flex gap-0.5">
            {ev.status !== 'happened' && <Small onClick={() => onFix('event', { ev, status: 'happened' })}>happened</Small>}
            {ev.status !== 'cancelled' && <Small onClick={() => onFix('event', { ev, status: 'cancelled' })}>{ev.status === 'planned' ? 'cancelled' : "didn't happen"}</Small>}
            <Small onClick={() => onFix('eventDate', { ev })}>date…</Small>
          </span>
        </li>
      ))}
    </ul>
  )
}

function Messages({ id }) {
  const [out, setOut] = useState(null)
  useEffect(() => {
    let live = true
    api.searchMessages({ entity: id, limit: 10 }).then((r) => live && setOut(r), () => live && setOut({ results: [] }))
    return () => { live = false }
  }, [id])
  if (!out) return <Loading lines={3} />
  if (!out.results.length) return <Empty>No messages mention it.</Empty>
  return (
    <ul className="divide-y divide-border/60">
      {out.results.map((m) => (
        <li key={m.chunk_id || m.source_id} className="py-1.5 text-sm">
          <a href={href('message', m.source_id)} className="text-info hover:underline">{m.channel} · {day(m.received_at)}</a>
          <p className="line-clamp-2 text-muted-foreground">{m.snippet}</p>
        </li>
      ))}
    </ul>
  )
}

// The entry as one readable page, built by the memory when opened (D-051): nothing is stored for it.
function ReadablePage({ id }) {
  const [open, setOpen] = useState(false)
  const [out, setOut] = useState(null)
  useEffect(() => {
    if (!open) return
    let live = true
    setOut(null)
    api.nodePage(id).then((r) => live && setOut(r), (e) => live && setOut({ error: e }))
    return () => { live = false }
  }, [id, open])
  if (!open) return <Small onClick={() => setOpen(true)} data-testid="show-page">Show readable page</Small>
  if (!out) return <Loading lines={6} />
  if (out.error) return <Empty>Could not build the page.</Empty>
  return (
    <div>
      <Small onClick={() => setOpen(false)}>Hide</Small>
      <pre className="mt-2 whitespace-pre-wrap break-words font-mono text-xs" data-testid="readable-page">{out.markdown}</pre>
    </div>
  )
}

// ---------------------------------------------------------------- the dialogs
function Dialogs({ dialog, close, node, apply, busy }) {
  const e = node.entity
  const names = node.names
  const [other, setOther] = useState(null)
  const [schema, setSchema] = useState(null)
  useEffect(() => { setOther(null) }, [dialog])
  useEffect(() => { if (dialog?.kind === 'addFact') loadSchema().then(setSchema) }, [dialog])
  const d = dialog || {}
  const common = { open: !!dialog, onOpenChange: (o) => !o && close(), busy }
  const fact = d.link && `${names[d.link.from_id]} ${nice(d.link.type)} ${names[d.link.to_id]}`

  if (d.kind === 'ended') return (
    <FixDialog {...common} title="It ended" description={fact} submitLabel="It ended"
      fields={[{ key: 'when', label: 'When did it end?', placeholder: '2026-09 (empty: today)', help: 'A year, a month or a day.' }]}
      onSubmit={(v) => apply(F.ended(d.link, names, e.id, v.when.trim()))} />
  )
  if (d.kind === 'dates') return (
    <FixDialog {...common} title="Fix the dates" description={fact}
      fields={[{ key: 'from', label: 'From', initial: d.link.valid_from || '', placeholder: 'empty: unknown' },
        { key: 'to', label: 'Until', initial: d.link.valid_to || '', placeholder: 'empty: still true' }]}
      onSubmit={(v) => apply(F.fixDates(d.link, names, e.id, v.from.trim(), v.to.trim()))} />
  )
  if (d.kind === 'edit' || d.kind === 'addDetail') return (
    <FixDialog {...common} title={d.kind === 'edit' ? `Edit ${nice(d.key)}` : 'Add a detail'} description={e.name}
      fields={[...(d.kind === 'addDetail' ? [{ key: 'key', label: 'Detail', placeholder: 'e.g. birthday, job, city', required: true }] : []),
        { key: 'value', label: 'Value', initial: d.value ?? '', required: true }]}
      onSubmit={(v) => apply(F.setDetail(e, (d.key || v.key.trim().toLowerCase().replaceAll(' ', '_')), v.value.trim()))} />
  )
  if (d.kind === 'eventDate') return (
    <FixDialog {...common} title="Fix the date" description={d.ev.title || nice(d.ev.kind)}
      fields={[{ key: 'when', label: 'It was on', initial: d.ev.occurred_on, required: true }]}
      onSubmit={(v) => apply(F.eventDate(d.ev, v.when.trim()))} />
  )
  if (d.kind === 'same' || d.kind === 'notSame') return (
    <FixDialog {...common} fields={[]} submitLabel={d.kind === 'same' ? 'Merge them' : 'They are different'}
      title={d.kind === 'same' ? `${e.name} is the same as…` : `${e.name} is not the same as…`}
      description={d.kind === 'same' ? `The other entry is merged into ${e.name} (its facts and names move here). Merges are not undone by Undo.`
        : 'They are kept apart and not suggested as duplicates again.'}
      onSubmit={() => other && apply(d.kind === 'same' ? F.same(e, other) : F.notSame(e, other))}>
      {() => <EntryPicker exclude={e.id} types={d.kind === 'same' ? [e.type] : undefined} onPick={setOther} picked={other} />}
    </FixDialog>
  )
  if (d.kind === 'addFact') {
    const rels = schema ? Object.entries(schema.link_types).filter(([, r]) => r.from.includes(e.type) || r.to.includes(e.type)) : []
    return (
      <FixDialog {...common} title="Add a fact" description={e.name} submitLabel="Add"
        fields={[{ key: 'from', label: 'Since (optional)', placeholder: '2026-07' }, { key: 'to', label: 'Until (optional)', placeholder: '' }]}
        onSubmit={(v) => {
          if (!other || !v.rel) return false
          const r = schema.link_types[v.rel]
          const reversed = !r.from.includes(e.type)
          return apply(F.addFact(e, v.rel, other, { reversed, from: v.from.trim(), to: v.to.trim() }))
        }}>
        {(v, setV) => (
          <>
            <div className="space-y-1.5">
              <span className="text-sm font-medium">Relation</span>
              <select className="h-9 w-full rounded-md border bg-transparent px-2 text-sm" value={v.rel || ''} data-testid="fix-rel"
                onChange={(ev) => setV({ ...v, rel: ev.target.value })}>
                <option value="">choose…</option>
                {rels.map(([k, r]) => <option key={k} value={k}>{r.from.includes(e.type) ? `${e.name} ${nice(k)} …` : `… ${nice(k)} ${e.name}`}</option>)}
              </select>
            </div>
            <div className="space-y-1.5">
              <span className="text-sm font-medium">With</span>
              <EntryPicker exclude={e.id} onPick={setOther} picked={other} />
            </div>
          </>
        )}
      </FixDialog>
    )
  }
  return null
}

// ---------------------------------------------------------------- the page
export default function EntryPage() {
  const { args } = useRoute()
  const id = args[0]
  const changed = useKb((s) => s.changed)
  const [node, setNode] = useState(null)
  const [error, setError] = useState(null)
  const [dialog, setDialog] = useState(null)

  const load = useCallback(() => api.node(id, { include_closed_links: true })
    .then((n) => { setNode(n); setError(null); if (n.redirected_from) navigate('entry', n.entity.id) }, setError), [id])
  useEffect(() => { setNode(null); load() }, [load, changed])
  const [busy, apply] = useFix(id, load)

  if (error) return <RemovedOrError error={error} what="entry" id={id} />
  if (!node) return <Loading lines={10} />
  const e = node.entity
  const names = node.names
  const onFix = (kind, x) => {
    if (kind === 'never') return apply(F.neverTrue(x, names, e.id))
    if (kind === 'confirm') return apply(F.confirmFact(x, names, e.id))
    if (kind === 'confirmDetail') return apply(F.confirmDetail(e, x.key, x.value))
    if (kind === 'remove') return apply(F.removeDetail(e, x.key))
    if (kind === 'event') return apply(F.eventStatus(x.ev, x.status))
    if (kind === 'ended' || kind === 'dates') return setDialog({ kind, link: x })
    setDialog({ kind, ...x })
  }
  const byState = Object.groupBy ? Object.groupBy(e.links, stateOf) : e.links.reduce((g, l) => ((g[stateOf(l)] ||= []).push(l), g), {})

  return (
    <div className="mx-auto max-w-5xl space-y-4">
      <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
        <h2 className="break-all text-xl font-semibold" data-testid="entry-name">{e.name}</h2>
        <Badge variant="outline">{nice(e.type)}</Badge>
        {e.aliases.length > 0 && <span className="text-sm text-muted-foreground">also {e.aliases.join(', ')}</span>}
        <span className="ml-auto flex flex-wrap gap-1">
          <Button size="sm" variant="secondary" onClick={() => setDialog({ kind: 'addFact' })}>Add a fact</Button>
          <Button size="sm" variant="secondary" onClick={() => setDialog({ kind: 'addDetail' })}>Add a detail</Button>
          <Button size="sm" variant="secondary" onClick={() => setDialog({ kind: 'same' })} data-testid="same-as">Same as…</Button>
          <Button size="sm" variant="secondary" onClick={() => setDialog({ kind: 'notSame' })}>Not the same as…</Button>
          <RemoveButton what="entry" id={e.id} name={e.name} />
        </span>
      </div>
      {e.summary && <p className="whitespace-pre-wrap text-sm text-muted-foreground">{e.summary}</p>}
      <p className="text-xs text-muted-foreground">
        From {node.provenance_summary.source_count} message(s) · first {day(node.provenance_summary.first_recorded)}{" "}
        · last {day(node.provenance_summary.last_recorded)}
      </p>

      <Section title="Details"><Details e={e} onFix={onFix} /></Section>
      <Section title="Facts">
        {GROUPS.filter(([k]) => byState[k]?.length).map(([k, label]) => (
          <div key={k} className="mb-3 last:mb-0" data-testid={`facts-${k}`}>
            <h4 className="text-xs uppercase tracking-wide text-muted-foreground">{label}</h4>
            <ul className="divide-y divide-border/60">
              {byState[k].map((l) => <Fact key={l.id} l={l} node={node} onFix={onFix} />)}
            </ul>
          </div>
        ))}
        {!e.links.length && <Empty>No facts yet.</Empty>}
      </Section>
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2 [&>*]:min-w-0">
        <Section title="Events"><Events node={node} onFix={onFix} /></Section>
        <Section title="Messages that mention it"><Messages id={e.id} /></Section>
      </div>
      <Section title="Readable page"><ReadablePage id={e.id} /></Section>
      <Dialogs dialog={dialog} close={() => setDialog(null)} node={node} apply={apply} busy={busy} />
    </div>
  )
}
