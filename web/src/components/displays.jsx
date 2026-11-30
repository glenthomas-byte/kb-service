// Displays for Home+'s right side, one per kind of item: a Slack thread, any other message, and an entry laid out
// by its type (the details and relations that matter for a table differ from a person's). All built from what
// the API already returns; no AI.
import { useEffect, useState } from 'react'
import { ExternalLink } from 'lucide-react'
import { api } from '@/lib/api'
import { day, factDates, nice } from '@/lib/format'
import { href } from '@/lib/route'
import { parseSlack } from '@/lib/slack'
import { cn } from '@/lib/utils'
import { Badge } from '@/components/ui/badge'
import { Empty } from '@/components/kb'

const at = (kind, id) => href('homeplus', kind, id)

function Field({ label, children }) {
  if (children == null || children === '' || (Array.isArray(children) && !children.length)) return null
  return (
    <div className="flex gap-3 text-sm">
      <dt className="w-28 shrink-0 text-muted-foreground">{label}</dt>
      <dd className="min-w-0 break-words">{children}</dd>
    </div>
  )
}

function Card({ title, right, children, testid }) {
  return (
    <div className="rounded-md border" data-testid={testid}>
      {title && (
        <div className="flex items-center gap-2 border-b px-3 py-1.5">
          <h3 className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">{title}</h3>
          <div className="ml-auto">{right}</div>
        </div>
      )}
      <div className="p-3">{children}</div>
    </div>
  )
}

function Mentions({ mentions }) {
  const known = (mentions || []).filter((m) => m.name)
  if (!known.length) return null
  return (
    <Card title={`Entries it mentions (${known.length})`}>
      <div className="flex flex-wrap gap-1.5">
        {known.map((m) => (
          <a key={m.entity_id} href={at('entry', m.entity_id)}
            className="rounded-full border px-2 py-0.5 text-xs hover:bg-secondary">
            {m.name} <span className="text-muted-foreground">· {nice(m.type)}</span>
          </a>
        ))}
      </div>
    </Card>
  )
}

function Sorted({ c }) {
  if (!c) return null
  return <span>{[c.relevant === false ? 'not relevant' : null, nice(c.kind), c.domain].filter(Boolean).join(' · ')}</span>
}

// ---------------------------------------------------------------- Slack
function SlackDisplay({ s }) {
  const t = parseSlack(s.text)
  const workspace = (s.account || '').replace(/^slack:/, '')
  const link = workspace && t.channelId && t.ts
    ? `https://${workspace}/archives/${t.channelId}/p${t.ts.replace('.', '')}` : null
  const people = [...new Set(t.posts.map((p) => p.who).filter(Boolean))]
  return (
    <div className="space-y-3" data-testid="display-slack">
      <Card title="Slack thread" right={link && (
        <a href={link} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1 text-xs text-info hover:underline">
          Open in Slack <ExternalLink className="h-3 w-3" />
        </a>)}>
        <dl className="space-y-1">
          <Field label="Channel"><span className="font-medium" data-testid="slack-channel">{t.channel ? `#${t.channel}` : t.channelId}</span></Field>
          <Field label="Workspace">{workspace}</Field>
          <Field label="Started">{t.started || day(s.received_at)}{t.by && <> by <b>{t.by}</b></>}</Field>
          <Field label="Replies">{Math.max(0, t.posts.length - 1)}</Field>
          <Field label="People">{people.join(', ')}</Field>
          <Field label="Sorted as"><Sorted c={s.classification} /></Field>
        </dl>
      </Card>
      <Card title={`Messages (${t.posts.length})`} testid="slack-posts">
        <ol className="space-y-3">
          {t.posts.map((p, i) => (
            <li key={i} className={cn('border-l-2 pl-3', i === 0 ? 'border-info' : 'border-border')}>
              {p.who && <div className="text-xs font-semibold">{p.who}</div>}
              <p className="whitespace-pre-wrap break-words text-sm leading-relaxed">{p.text}</p>
            </li>
          ))}
        </ol>
      </Card>
      <Mentions mentions={s.mentions} />
    </div>
  )
}

// ---------------------------------------------------------------- any other message
const who = (p) => (p ? p.name || p.email || p.handle : null)

function MessageDisplay({ s }) {
  return (
    <div className="space-y-3" data-testid="display-message">
      <Card title={`${nice(s.channel)} message`}>
        <dl className="space-y-1">
          <Field label="From">{who(s.author)}</Field>
          <Field label="With">{(s.participants || []).map(who).filter(Boolean).join(', ')}</Field>
          <Field label="Received">{day(s.received_at)}</Field>
          <Field label="About">{s.reference_time}</Field>
          <Field label="Account">{s.account}</Field>
          <Field label="Sorted as"><Sorted c={s.classification} /></Field>
        </dl>
      </Card>
      <Card title="Text">
        <p className="whitespace-pre-wrap break-words text-sm leading-relaxed">{s.text}</p>
      </Card>
      <Mentions mentions={s.mentions} />
    </div>
  )
}

export function SourceDisplay({ s }) {
  return s.channel === 'slack' && s.text.startsWith('[#') ? <SlackDisplay s={s} /> : <MessageDisplay s={s} />
}

// ---------------------------------------------------------------- entries, by type
// How a relation reads from each end: [from this entry, to this entry].
const PHRASE = {
  owned_by: ['Owned by', 'Owns'], owns: ['Owns', 'Owned by'], has_column: ['Columns', 'In table'],
  reads_from: ['Reads from', 'Read by'], writes_to: ['Writes to', 'Written by'], derived_from: ['Built from', 'Feeds'],
  governs: ['Governs', 'Governed by'], affects: ['Affects', 'Affected by'], references: ['Mentions', 'Mentioned by'],
  delivered_to: ['Delivered to', 'Receives'], composed_of: ['Steps', 'Part of process'], part_of: ['Part of', 'Contains'],
  defined_by: ['Defined in', 'Defines'], replaced_by: ['Replaced by', 'Replaces'], member_of: ['Member of', 'Members'],
  works_at: ['Works at', 'People who work here'], produces: ['Produces', 'Produced by'], joins_to: ['Joins to', 'Joined from'],
  computed_from: ['Computed from', 'Used to compute'], related_to: ['Family', 'Family'], knows: ['Knows', 'Known by'],
  encountered: ['Met', 'Met'], lives_in: ['Lives in', 'Who lives here'], located_in: ['Located in', 'What is here'],
}
// For each type: the details to show first, and the relations in the order that matters for it.
const TYPES = {
  table: { fields: ['database', 'schema', 'grain', 'owner'],
    order: ['Columns', 'Built from', 'Feeds', 'Read by', 'Written by', 'Owned by', 'Affected by', 'Mentioned by', 'Replaced by', 'Replaces'] },
  column: { fields: ['data_type', 'nullable', 'description'], order: ['In table', 'Used to compute'] },
  metric: { fields: ['definition', 'unit', 'owner'], order: ['Computed from', 'Built from', 'Feeds', 'Affected by', 'Owned by'] },
  business_rule: { fields: ['statement', 'condition', 'owner'], order: ['Governs', 'Affects', 'Mentions', 'Owned by', 'Defined in'] },
  process: { fields: ['schedule', 'owner'],
    order: ['Steps', 'Reads from', 'Writes to', 'Produces', 'Delivered to', 'Owned by', 'Governed by', 'Affected by', 'Defined in', 'Part of', 'Contains'] },
  step: { fields: ['order', 'sql_uri'], order: ['Part of process', 'Reads from', 'Writes to', 'Produces'] },
  person: { fields: ['job', 'email', 'phone', 'birthday'], order: ['Works at', 'Member of', 'Owns', 'Family', 'Knows', 'Met', 'Lives in'] },
  group: { fields: ['schedule'], order: ['Members', 'Member of', 'Owns', 'Mentioned by'] },
  organization: { fields: ['industry', 'website'], order: ['People who work here', 'Members', 'Receives', 'Owns', 'Mentioned by'] },
  document: { fields: ['doc_type', 'uri'], order: ['Defines', 'Owned by', 'Produced by'] },
  place: { fields: ['address', 'city', 'country'], order: ['What is here', 'Who lives here'] },
  event: { fields: ['date', 'end_date', 'location'], order: ['Members'] },
}

let schemaCache = null
const typeInfo = () => (schemaCache ||= api.schema().catch(() => ({ entity_types: {} })))

function Value({ v }) {
  const s = typeof v === 'string' ? v : JSON.stringify(v)
  return /^https?:\/\//.test(s)
    ? <a href={s} target="_blank" rel="noreferrer" className="text-info hover:underline">{s}</a> : <>{s}</>
}

// A summary starts with its type ("Table. owned by …"): the card shows the type as a badge already.
const shortSummary = (t, s) => (s || '').replace(new RegExp(`^${nice(t)}\\.\\s*`, 'i'), '')

// One linked entry, as a card: name, type, its own summary, the details that matter for its type, and what is
// recorded on the link (its attributes, dates, whether it is confirmed).
function LinkedCard({ b, l }) {
  const attrs = Object.entries(l.attributes || {})
  const summary = shortSummary(b.type, b.summary)
  const extra = Object.entries(b.details).filter(([, v]) => !summary.includes(String(v).slice(0, 40)))   // not said already
  return (
    <a href={at('entry', b.id)} data-testid={`card-${b.name}`}
      className="block rounded-md border p-2.5 transition hover:border-info/60 hover:bg-secondary/40">
      <div className="flex items-start gap-2">
        <span className="min-w-0 break-words text-sm font-medium text-info">{b.name}</span>
        <Badge variant="outline" className="ml-auto shrink-0 px-1 py-0 text-[10px]">{nice(b.type)}</Badge>
      </div>
      {summary && <p className="mt-1 line-clamp-2 text-xs text-muted-foreground">{summary}</p>}
      {extra.length > 0 && (
        <dl className="mt-1.5 space-y-0.5 text-xs">
          {extra.map(([k, v]) => (
            <div key={k} className="flex gap-1.5"><dt className="shrink-0 text-muted-foreground">{nice(k)}:</dt>
              <dd className="line-clamp-2 min-w-0 break-words">{v}</dd></div>
          ))}
        </dl>
      )}
      <div className="mt-1.5 flex flex-wrap items-center gap-1.5 text-[11px] text-muted-foreground">
        {attrs.map(([k, v]) => <Badge key={k} variant="secondary" className="px-1 py-0 text-[10px]">{nice(k)}: {v}</Badge>)}
        {factDates(l) && <span>{factDates(l)}</span>}
        {l.status !== 'confirmed' && (
          <Badge variant="outline" className="px-1 py-0 text-[10px]">{l.status === 'proposed' ? 'unconfirmed' : l.status}</Badge>
        )}
        <span className="ml-auto">{b.sources} message{b.sources === 1 ? '' : 's'}</span>
      </div>
    </a>
  )
}

// Columns read better as a table than as dozens of cards.
function ColumnTable({ rows }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-sm" data-testid="column-table">
        <thead><tr className="text-left text-xs text-muted-foreground">
          <th className="py-1 pr-3 font-normal">name</th><th className="py-1 pr-3 font-normal">type</th>
          <th className="py-1 font-normal">description</th></tr></thead>
        <tbody>
          {rows.map(({ b }) => (
            <tr key={b.id} className="border-t border-border/60 align-top">
              <td className="py-1 pr-3"><a href={at('entry', b.id)} title={b.name}
                className="break-all text-info hover:underline">{b.name.split('.').pop()}</a></td>
              <td className="py-1 pr-3 text-xs">{b.details.data_type || ''}</td>
              <td className="py-1 text-xs text-muted-foreground">{b.details.description || shortSummary(b.type, b.summary)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

const SHOWN = 6
function RelationSection({ label, rows }) {
  const [all, setAll] = useState(false)
  const columns = rows.every(({ b }) => b.type === 'column')
  const shown = all || columns ? rows : rows.slice(0, SHOWN)
  return (
    <section data-testid={`rel-${label}`}>
      <h3 className="mb-1.5 flex items-center gap-2 text-xs font-semibold uppercase tracking-wide text-muted-foreground">
        {label} <Badge variant="outline" className="px-1 py-0 text-[10px]">{rows.length}</Badge>
      </h3>
      {columns ? <ColumnTable rows={rows} /> : (
        <div className="grid gap-2 sm:grid-cols-2 2xl:grid-cols-3">
          {shown.map(({ b, l }) => <LinkedCard key={l.id} b={b} l={l} />)}
        </div>
      )}
      {!columns && rows.length > SHOWN && (
        <button type="button" onClick={() => setAll(!all)} className="mt-1.5 text-xs text-info hover:underline">
          {all ? 'show fewer' : `show all ${rows.length}`}</button>
      )}
    </section>
  )
}

// The messages it came from, grouped by Slack channel / source.
function FromMessages({ messages, total }) {
  const groups = {}
  for (const m of messages) (groups[m.place || nice(m.channel)] ||= []).push(m)
  const entries = Object.entries(groups).sort((a, b) => b[1].length - a[1].length)
  return (
    <Card title={`From these messages (${total})`} testid="from-messages">
      {!entries.length ? <Empty>No messages mention it.</Empty> : (
        <div className="space-y-3">
          {entries.map(([place, ms]) => <MessageGroup key={place} place={place} ms={ms} />)}
          {total > messages.length && <p className="text-xs text-muted-foreground">Showing the newest {messages.length}.</p>}
        </div>
      )}
    </Card>
  )
}

function MessageGroup({ place, ms }) {
  const [all, setAll] = useState(false)
  return (
    <div>
      <div className="mb-1 flex items-center gap-2 text-xs font-semibold">{place}
        <Badge variant="outline" className="px-1 py-0 text-[10px]">{ms.length}</Badge></div>
      <ul className="space-y-1">
        {(all ? ms : ms.slice(0, 5)).map((m) => (
          <li key={m.id} className="text-sm">
            <a href={at('message', m.id)} className="flex gap-2 hover:underline">
              <span className="shrink-0 text-xs text-muted-foreground">{day(m.received_at)}</span>
              <span className="line-clamp-1 min-w-0">{m.snippet}</span>
            </a>
          </li>
        ))}
      </ul>
      {ms.length > 5 && <button type="button" onClick={() => setAll(!all)} className="mt-1 text-xs text-info hover:underline">
        {all ? 'show fewer' : `show all ${ms.length}`}</button>}
    </div>
  )
}

export function EntryDisplay({ view }) {
  const [types, setTypes] = useState(null)
  const [showEnded, setShowEnded] = useState(false)
  useEffect(() => { typeInfo().then((s) => setTypes(s.entity_types || {})) }, [])
  const e = view.entity
  const cfg = TYPES[e.type] || { fields: [], order: [] }
  const details = { ...e.free_attributes, ...e.attributes }
  const keys = [...cfg.fields.filter((k) => k in details), ...Object.keys(details).filter((k) => !cfg.fields.includes(k) && !k.startsWith('_')).sort()]
  const claimed = Object.entries(e.claims || {}).filter(([k]) => !(k in details))
  const brief = (id, type) => view.neighbours[id] || { id, name: view.names[id] || id, type, summary: '', details: {}, sources: 0 }

  const current = e.links.filter((l) => !l.valid_to && l.status !== 'retracted')
  const ended = e.links.filter((l) => l.valid_to || l.status === 'retracted')
  const groups = {}
  for (const l of current) {
    const out = l.from_id === e.id
    const label = (PHRASE[l.type] || [nice(l.type), `${nice(l.type)} (to this)`])[out ? 0 : 1]
    ;(groups[label] ||= []).push({ l, b: brief(out ? l.to_id : l.from_id, out ? l.to_type : l.from_type) })
  }
  const labels = [...cfg.order.filter((k) => groups[k]), ...Object.keys(groups).filter((k) => !cfg.order.includes(k)).sort()]

  return (
    <div className="space-y-4" data-testid="display-entry">
      <Card>
        <div className="flex flex-wrap items-center gap-2">
          <Badge variant="outline">{nice(e.type)}</Badge>
          {e.context && <Badge variant="secondary">{e.context}</Badge>}
          <span className="text-xs text-muted-foreground">from {view.source_count} message(s) · last {day(view.last_recorded)}</span>
        </div>
        {types?.[e.type]?.description && <p className="mt-1 text-xs italic text-muted-foreground">{types[e.type].description}</p>}
        {e.aliases?.length > 0 && <p className="mt-2 text-xs text-muted-foreground">also called: {e.aliases.join(', ')}</p>}
        {e.summary && <p className="mt-2 text-sm">{shortSummary(e.type, e.summary)}</p>}
      </Card>

      {view.attention.length > 0 && (
        <div className="rounded-md border border-warning/50 bg-warning/10 p-3" data-testid="attention">
          <h3 className="mb-1 text-xs font-semibold uppercase tracking-wide">Needs your look ({view.attention.length})</h3>
          <ul className="space-y-1 text-sm">
            {view.attention.map((a) => (
              <li key={a.id}><a href={at('item', a.id)} className="hover:underline">{a.summary_line}</a></li>
            ))}
          </ul>
        </div>
      )}

      {(keys.length > 0 || claimed.length > 0) && (
        <Card title="Details" testid="entry-details">
          <dl className="space-y-1">
            {keys.map((k) => <Field key={k} label={nice(k)}><Value v={details[k]} /></Field>)}
            {claimed.map(([k, vs]) => (
              <Field key={k} label={nice(k)}>
                <Value v={vs[vs.length - 1]?.value} /> <Badge variant="outline" className="ml-1 px-1 py-0 text-[10px]">unconfirmed</Badge>
              </Field>
            ))}
          </dl>
        </Card>
      )}

      {labels.length > 0
        ? <div className="space-y-4">{labels.map((label) => <RelationSection key={label} label={label} rows={groups[label]} />)}</div>
        : <Card><Empty>No current facts.</Empty></Card>}

      {ended.length > 0 && (
        <div>
          <button type="button" onClick={() => setShowEnded(!showEnded)} className="text-xs text-info hover:underline">
            {showEnded ? 'hide' : 'show'} {ended.length} ended or withdrawn fact{ended.length === 1 ? '' : 's'}</button>
          {showEnded && (
            <ul className="mt-1 space-y-1 text-sm text-muted-foreground">
              {ended.map((l) => {
                const out = l.from_id === e.id
                const other = out ? l.to_id : l.from_id
                return (
                  <li key={l.id}>
                    {(PHRASE[l.type] || [nice(l.type), nice(l.type)])[out ? 0 : 1]}{' '}
                    <a href={at('entry', other)} className="hover:underline">{view.names[other] || other}</a>
                    {factDates(l) && ` · ${factDates(l)}`}{l.status === 'retracted' && ' · withdrawn'}
                  </li>
                )
              })}
            </ul>
          )}
        </div>
      )}

      <FromMessages messages={view.messages} total={view.messages_total} />

      {view.asked.length > 0 && (
        <Card title={`Asked about it (${view.asked.length})`} testid="asked">
          <ul className="space-y-1 text-sm">
            {view.asked.map((a) => (
              <li key={a.id} className="flex gap-2">
                <span className="shrink-0 text-xs text-muted-foreground">{day(a.created_at)}</span>
                <a href={at('answer', a.id)} className="text-info hover:underline">{a.question}</a>
              </li>
            ))}
          </ul>
        </Card>
      )}
    </div>
  )
}
