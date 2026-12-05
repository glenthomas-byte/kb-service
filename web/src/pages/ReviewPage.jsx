// To review (plan 11.1): everything waiting for the owner, reminders first, then unconfirmed claims by thread
// (D-036 item 4). The selected item opens on the right with its message(s) and the buttons that settle it.
// Addresses: #/review, #/review/item/<proposal id>, #/review/claims/<group key>.
import { useCallback, useEffect, useState } from 'react'
import { toast } from 'sonner'
import { ArrowLeftRight, Check, X } from 'lucide-react'
import { useKb } from '@/store/kb'
import { api } from '@/lib/api'
import { href, navigate, useRoute } from '@/lib/route'
import { cn } from '@/lib/utils'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Empty, EntryCard, ErrorAlert, Flags, Loading, MessageCard, Section } from '@/components/kb'
import { day, nice } from '@/lib/format'

const claimText = (line) => line.replace(/^claim: /, '').replace(/ \(unconfirmed\)$/, '')

// Run one action with a busy flag; toast the outcome; then `after`.
function useAction() {
  const [busy, setBusy] = useState(null)
  const run = async (key, fn, done, after) => {
    setBusy(key)
    try {
      await fn()
      toast.success(done)
      after?.()
    } catch (e) {
      toast.error(e.message, { description: e.hint })
    } finally {
      setBusy(null)
    }
  }
  return [busy, run]
}

// ---------------------------------------------------------------- the lists on the left
function ItemList({ items, groups, selected }) {
  return (
    <div className="space-y-4">
      <div>
        <h3 className="mb-1.5 text-xs font-semibold uppercase tracking-wide text-muted-foreground">
          Waiting for you <span className="font-mono">{items.length}</span>
        </h3>
        <ul className="space-y-1" data-testid="review-items">
          {items.map((i) => (
            <li key={i.id}>
              <a href={href('review', 'item', i.id)}
                className={cn('block rounded-md border px-3 py-2 transition',
                  selected === i.id ? 'border-primary bg-card' : 'hover:bg-card/60')}>
                <div className="break-words text-sm">{i.summary_line}</div>
                <div className="mt-1 flex items-center gap-2 text-xs text-muted-foreground">
                  <Flags flags={i.flags} /><span className="ml-auto">{day(i.created_at)}</span>
                </div>
              </a>
            </li>
          ))}
          {!items.length && <li><Empty>Nothing waiting.</Empty></li>}
        </ul>
      </div>
      <div>
        <h3 className="mb-1.5 text-xs font-semibold uppercase tracking-wide text-muted-foreground">
          Unconfirmed claims, by thread <span className="font-mono">{groups.reduce((n, g) => n + g.claims.length, 0)}</span>
        </h3>
        <ul className="space-y-1" data-testid="claim-groups">
          {groups.map((g) => (
            <li key={g.key}>
              <a href={href('review', 'claims', g.key)}
                className={cn('block rounded-md border px-3 py-2 transition',
                  selected === g.key ? 'border-primary bg-card' : 'hover:bg-card/60')}>
                <div className="flex items-start gap-2">
                  <span className="min-w-0 flex-1 truncate text-sm">{g.title}</span>
                  <Badge variant="warning">{g.claims.length}</Badge>
                </div>
                <div className="mt-1 text-xs text-muted-foreground">{g.channel} · {day(g.received_at)}</div>
              </a>
            </li>
          ))}
          {!groups.length && <li><Empty>No unconfirmed claims.</Empty></li>}
        </ul>
      </div>
    </div>
  )
}

// ---------------------------------------------------------------- one waiting item
function Messages({ sources }) {
  if (!sources?.length) return null
  return (
    <div className="space-y-2">
      <h4 className="text-xs uppercase tracking-wide text-muted-foreground">From</h4>
      {sources.map((s) => <MessageCard key={s.id} source={s} />)}
    </div>
  )
}

function MergeItem({ p, onDone }) {
  const [swap, setSwap] = useState(false)
  const [busy, run] = useAction()
  const keep = swap ? p.target.drop_id : p.target.keep_id
  const drop = swap ? p.target.keep_id : p.target.drop_id
  return (
    <div className="space-y-3">
      <p className="break-words text-sm">Are these the same thing? {p.target.reason && <span className="text-muted-foreground">— {p.target.reason}</span>}</p>
      <div className="grid grid-cols-1 gap-3 md:grid-cols-[1fr_auto_1fr] md:items-start [&>*]:min-w-0">
        <EntryCard id={keep} label="keep this one" />
        <Button variant="ghost" size="sm" className="self-center" onClick={() => setSwap(!swap)} title="Keep the other one's name instead">
          <ArrowLeftRight className="h-4 w-4" />
        </Button>
        <EntryCard id={drop} label="merged into it" />
      </div>
      <div className="flex flex-wrap gap-2">
        <Button disabled={!!busy} data-testid="merge" onClick={() => run('merge',
          () => api.merge(keep, drop, 'the owner: the same (web)'), 'Merged', onDone)}>
          <Check className="h-4 w-4" /> Same — merge
        </Button>
        <Button variant="secondary" disabled={!!busy} data-testid="not-same" onClick={() => run('different',
          () => api.rejectMerge(keep, drop, 'the owner: different (web)'), 'Kept apart; not asked again', onDone)}>
          <X className="h-4 w-4" /> Different
        </Button>
      </div>
    </div>
  )
}

function SchemaItem({ p }) {
  const [k, v] = Object.entries(p.schema_change || {})[0] || []
  const what = {
    add_attribute: (x) => `a new detail “${x.name}” for ${nice(x.type)} entries`,
    add_entity_type: (x) => `a new kind of entry “${nice(x.name)}”`,
    add_link_type: (x) => `a new relation “${nice(x.name)}”${x.from ? ` (${x.from} → ${x.to})` : ''}`,
    add_event_kind: (x) => `a new kind of event “${nice(x.name)}”`,
    add_link_endpoint: (x) => `allow “${nice(x.link_type || x.name)}” between ${x.from || '…'} and ${x.to || '…'}`,
    rename: (x) => `rename “${x.old || x.from}” to “${x.new || x.to}”`,
  }[k]
  return (
    <div className="space-y-2 text-sm">
      <p>Add to your vocabulary: <b>{what ? what(v) : nice(k)}</b></p>
      {p.edits?.reason && <p className="text-muted-foreground">Why: {p.edits.reason}</p>}
      {v?.description && <p className="text-muted-foreground">{v.description}</p>}
    </div>
  )
}

function ChangeItem({ p, summary }) {
  return (
    <div className="space-y-2 text-sm">
      <p>{summary}</p>
      {p.invalidations?.map((inv, i) => (
        <p key={i} className="text-muted-foreground">
          {inv.action === 'retract' ? 'Withdraw as never true' : `End it (${inv.at})`} — because: “{inv.reason}”
        </p>
      ))}
      {p.links?.length > 0 && (
        <ul className="list-disc pl-5 text-muted-foreground">
          {p.links.map((l, i) => <li key={i}>{nice(l.type)}: “{l.evidence}”</li>)}
        </ul>
      )}
    </div>
  )
}

// D-059: a never-store rule an AI app suggested. Accepting confirms the rule and its level; both can be changed first.
export const FIELD_LABELS = { from: 'from', to: 'to', label: 'label', channel: 'channel', subject: 'subject has', text: 'text has' }
const splitValues = (s) => s.split(',').map((x) => x.trim()).filter(Boolean)

function NeverStoreItem({ p, onDone }) {
  const t = p.target || {}
  const [levels, setLevels] = useState(null)
  const [name, setName] = useState(t.name || '')
  const [level, setLevel] = useState(t.level || '')
  const [when, setWhen] = useState(() => Object.fromEntries(Object.entries(t.when || {}).map(([k, v]) => [k, v.join(', ')])))
  const [busy, run] = useAction()
  useEffect(() => { api.neverRules().then((r) => setLevels(r.levels)).catch(() => setLevels([])) }, [])
  const changes = () => ({ name, level, when: Object.fromEntries(Object.entries(when).map(([k, v]) => [k, splitValues(v)])) })
  return (
    <div className="space-y-3 text-sm" data-testid="never-suggestion">
      <p><b>{t.suggested_by || 'An AI app'}</b> suggests: never store messages matching this rule.
        {t.reason && <span className="text-muted-foreground"> Why: “{t.reason}”</span>}</p>
      <label className="block">Name
        <Input value={name} onChange={(e) => setName(e.target.value)} className="mt-1 w-72" data-testid="never-name" />
      </label>
      <div className="space-y-1">
        {Object.keys(when).map((k) => (
          <label key={k} className="flex items-center gap-2">
            <span className="w-24 text-muted-foreground">{FIELD_LABELS[k] || k}</span>
            <Input value={when[k]} onChange={(e) => setWhen({ ...when, [k]: e.target.value })} className="flex-1"
              data-testid={`never-when-${k}`} />
          </label>
        ))}
        <p className="text-xs text-muted-foreground">Several values: separate with commas (any of them counts).</p>
      </div>
      <label className="block">Applies to
        <select value={level} onChange={(e) => setLevel(e.target.value)} data-testid="never-level"
          className="ml-2 h-8 rounded-md border bg-transparent px-2 text-sm">
          {(levels || []).map((l) => <option key={l.id} value={l.id}>{l.compartment ? '\u00a0\u00a0' : ''}{l.label}</option>)}
        </select>
      </label>
      <p className="text-xs text-muted-foreground">Accepting confirms the rule and where it applies. Matching messages are dropped
        before saving from then on; messages already stored are not changed.</p>
      <div className="flex flex-wrap gap-2">
        <Button disabled={!!busy || !level || !name.trim()} data-testid="never-accept"
          onClick={() => run('accept', () => api.neverAccept(p.id, changes()), 'Rule on: matching messages will not be stored', onDone)}>
          <Check className="h-4 w-4" /> Accept the rule
        </Button>
        <Button variant="secondary" disabled={!!busy} data-testid="never-reject"
          onClick={() => run('reject', () => api.neverReject(p.id, 'the owner said no (web)'), 'Declined', onDone)}>
          <X className="h-4 w-4" /> No
        </Button>
      </div>
    </div>
  )
}

export function ItemDetail({ id, item, onDone }) {
  const [data, setData] = useState(null)
  const [error, setError] = useState(null)
  const [busy, run] = useAction()
  useEffect(() => {
    let live = true
    setData(null); setError(null)
    api.proposal(id).then((d) => live && setData(d), (e) => live && setError(e))
    return () => { live = false }
  }, [id])
  if (error) return <ErrorAlert error={error} />
  if (!data) return <Loading lines={8} />
  const p = data.proposal
  if (p.status !== 'open') return <Empty>This item was already settled ({p.status}).</Empty>
  return (
    <Section title={item ? item.summary_line.split(':')[0] : p.kind} right={<Flags flags={p.flags} />}>
      <div className="space-y-4" data-testid="review-detail">
        {p.kind === 'merge' ? <MergeItem p={p} onDone={onDone} />
          : p.kind === 'never_store' ? <NeverStoreItem p={p} onDone={onDone} /> : (
          <>
            {p.kind === 'schema' ? <SchemaItem p={p} /> : <ChangeItem p={p} summary={item?.summary_line} />}
            <div className="flex flex-wrap gap-2">
              <Button disabled={!!busy} data-testid="confirm"
                onClick={() => run('confirm', () => api.confirm(p.id), 'Done', onDone)}>
                <Check className="h-4 w-4" /> {p.kind === 'schema' ? 'Approve' : 'Yes, do it'}
              </Button>
              <Button variant="secondary" disabled={!!busy} data-testid="reject"
                onClick={() => run('reject', () => api.reject(p.id, 'the owner said no (web)'), 'Declined', onDone)}>
                <X className="h-4 w-4" /> No
              </Button>
            </div>
          </>
        )}
        <Messages sources={data.sources} />
      </div>
    </Section>
  )
}

// ---------------------------------------------------------------- a claims group
export function ClaimsDetail({ group, onDone }) {
  const [busy, run] = useAction()
  const [reason, setReason] = useState('')
  const [sources, setSources] = useState(null)
  useEffect(() => {
    let live = true
    setSources(null)
    Promise.all(group.source_ids.map((i) => api.source(i).catch(() => null)))
      .then((ss) => live && setSources(ss.filter(Boolean).map((s) => ({ ...s, evidence_spans: [] }))))
    return () => { live = false }
  }, [group])
  const ids = group.claims.map((c) => c.id)
  return (
    <Section title={`${group.claims.length} unconfirmed claim${group.claims.length > 1 ? 's' : ''}`}
      right={<span className="text-xs text-muted-foreground">{group.channel} · {day(group.received_at)}</span>}>
      <div className="space-y-4" data-testid="claims-detail">
        <div>
          <p className="text-sm font-medium">{group.title}</p>
          {group.preview && <p className="mt-1 text-sm text-muted-foreground">{group.preview}</p>}
        </div>
        <p className="text-sm text-muted-foreground">
          These were said tentatively (“I think”, “maybe”) or the AI was unsure. They are already stored and used,
          marked unconfirmed. Confirm the ones that are right; reject the ones that are not.
        </p>
        <ul className="space-y-1.5">
          {group.claims.map((c) => (
            <li key={c.id} className="flex items-start gap-2 rounded-md border px-3 py-2 text-sm">
              <span className="min-w-0 flex-1 break-words">{claimText(c.summary_line)}</span>
              <Button size="sm" variant="ghost" disabled={!!busy} title="Confirm" data-testid="claim-confirm"
                onClick={() => run(c.id, () => api.decideClaims([c.id], true), 'Confirmed', onDone)}>
                <Check className="h-4 w-4 text-success" />
              </Button>
              <Button size="sm" variant="ghost" disabled={!!busy} title="Reject"
                onClick={() => run(c.id, () => api.decideClaims([c.id], false, 'the owner: not true (web)'), 'Rejected', onDone)}>
                <X className="h-4 w-4 text-destructive" />
              </Button>
            </li>
          ))}
        </ul>
        <div className="flex flex-wrap items-center gap-2">
          <Button disabled={!!busy} data-testid="confirm-all"
            onClick={() => run('all', () => api.decideClaims(ids, true), `Confirmed ${ids.length}`, onDone)}>
            <Check className="h-4 w-4" /> Confirm all
          </Button>
          <Button variant="secondary" disabled={!!busy} data-testid="reject-all"
            onClick={() => run('all', () => api.decideClaims(ids, false, reason || 'the owner: not true (web)'),
              `Rejected ${ids.length}`, onDone)}>
            <X className="h-4 w-4" /> Reject all
          </Button>
          <Input className="h-8 max-w-xs" placeholder="why (optional, when rejecting)" value={reason}
            onChange={(e) => setReason(e.target.value)} />
        </div>
        {sources ? <Messages sources={sources} /> : <Loading lines={3} />}
      </div>
    </Section>
  )
}

// ---------------------------------------------------------------- the page
export default function ReviewPage() {
  const { args } = useRoute()
  const changed = useKb((s) => s.changed)
  const loadOverview = useKb((s) => s.loadOverview)
  const [items, setItems] = useState(null)
  const [groups, setGroups] = useState(null)
  const [error, setError] = useState(null)

  const load = useCallback(async () => {
    try {
      const [p, g] = await Promise.all([api.pending({ limit: 100 }), api.claimGroups()])
      setItems(p.proposals)
      setGroups(g.groups)
      setError(null)
      return { items: p.proposals, groups: g.groups }
    } catch (e) {
      setError(e)
      return null
    }
  }, [])
  useEffect(() => { load() }, [load, changed])

  const [kind, key] = args
  const item = kind === 'item' ? items?.find((i) => i.id === key) : null
  const group = kind === 'claims' ? groups?.find((g) => g.key === key) : null

  // after a decision: reload, then open the next thing of the same kind (or the first of the other)
  const onDone = async () => {
    const fresh = await load()
    loadOverview()
    if (!fresh) return
    const list = kind === 'claims' ? fresh.groups : fresh.items
    const next = list.find((x) => (x.key || x.id) === key) || list[0]      // stay while the group has claims left
    if (next) navigate('review', kind, kind === 'claims' ? next.key : next.id)
    else navigate('review')
  }

  if (error) return <ErrorAlert error={error} />
  if (!items || !groups) return <Loading lines={10} />
  return (
    <div className="grid gap-4 lg:grid-cols-[380px_1fr] [&>*]:min-w-0">
      <ItemList items={items} groups={groups} selected={key} />
      <div>
        {kind === 'item' && key ? <ItemDetail key={key} id={key} item={item} onDone={onDone} />
          : group ? <ClaimsDetail key={group.key + group.claims.length} group={group} onDone={onDone} />
          : kind === 'claims' ? <Empty>This group has no unconfirmed claims left.</Empty>
          : <Empty>{items.length + groups.length ? 'Pick an item on the left.' : 'Nothing is waiting for you.'}</Empty>}
      </div>
    </div>
  )
}
