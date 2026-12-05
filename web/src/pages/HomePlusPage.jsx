// Home+ : browse the whole memory as a tree on the left (Waiting for you, Content, Knowledge, Answers), and open what is picked on
// the right in its raw form. The left panel can be resized by dragging its edge. Address: #/homeplus/<kind>/<id>.
import { createContext, useCallback, useContext, useEffect, useRef, useState } from 'react'
import { ChevronDown, ChevronRight, ExternalLink } from 'lucide-react'
import { api } from '@/lib/api'
import { day, nice } from '@/lib/format'
import { href, navigate, useRoute } from '@/lib/route'
import { cn } from '@/lib/utils'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Empty, ErrorAlert, Loading } from '@/components/kb'
import { EntryDisplay, SourceDisplay } from '@/components/displays'
import { parseSlack } from '@/lib/slack'
import { ClaimsDetail, ItemDetail } from '@/pages/ReviewPage'
import { SyncStatus } from '@/components/sync'
import { useKb } from '@/store/kb'
import { toast } from 'sonner'

// Kinds of entry, grouped the way a person thinks of them; a type not listed here goes under "Other".
const GROUPS = [
  ['People and teams', ['person', 'group', 'organization']],
  ['Data', ['table', 'column', 'metric']],
  ['How things work', ['process', 'step', 'business_rule']],
  ['Documents', ['document']],
  ['Places and events', ['place', 'event']],
]
const PAGE = 200
const WIDTH_KEY = 'kb.homeplus.width'
const MIN_W = 200
const MAX_W = 700

function readWidth() {
  try { return Math.min(MAX_W, Math.max(MIN_W, Number(localStorage.getItem(WIDTH_KEY)) || 340)) } catch { return 340 }
}

// ---------------------------------------------------------------- the tree's branches (loaded when opened)
// A node: { key, label, count?, load?: () => Promise<node[]>, pick?: { kind, id } }
const more = (key, load) => ({ key, label: 'Load more…', more: true, load })

// The entry being shown on the right: its type's list keeps loading pages until it is in it (at most 20 pages).
let wanted = null
// The context the tree shows (D-055): one context, or "all" (every one but the private ones). Kept in this browser.
const CONTEXT_KEY = 'kb.homeplus.context'
const view = { context: (() => { try { return localStorage.getItem(CONTEXT_KEY) || 'all' } catch { return 'all' } })() }
const inView = (params = {}) => ({ ...params, context: view.context })

function entriesOf(type, cursor, pages = 0) {
  return api.listNodes(inView({ type, sort: 'name', limit: PAGE, cursor })).then((r) => {
    const rows = r.nodes.map((n) => ({ key: `entry:${n.id}`, label: n.name, pick: { kind: 'entry', id: n.id } }))
    if (r.next_cursor && wanted && !r.nodes.some((n) => n.id === wanted) && pages < 20) {
      return entriesOf(type, r.next_cursor, pages + 1).then((rest) => [...rows, ...rest])
    }
    return [...rows, ...(r.next_cursor ? [more(`more:${type}:${r.next_cursor}`, () => entriesOf(type, r.next_cursor))] : [])]
  })
}

// Where a type sits in the tree: Knowledge → its group → the type.
function pathTo(type) {
  const group = (GROUPS.find(([, ts]) => ts.includes(type)) || ['Other'])[0]
  return ['knowledge', `group:${group}`, `type:${type}`]
}
const Reveal = createContext({ keys: new Set(), n: 0 })

function knowledge() {
  return api.listNodes(inView({ limit: 1 })).then(({ by_type: by }) => {
    const known = new Set(GROUPS.flatMap(([, ts]) => ts))
    const groups = [...GROUPS, ['Other', Object.keys(by).filter((t) => !known.has(t))]]
    return groups
      .map(([label, types]) => [label, types.filter((t) => by[t])])
      .filter(([, types]) => types.length)
      .map(([label, types]) => ({
        key: `group:${label}`, label, count: types.reduce((n, t) => n + by[t], 0),
        load: () => Promise.resolve(types.map((t) => ({
          key: `type:${t}`, label: nice(t), count: by[t], load: () => entriesOf(t),
        }))),
      }))
  })
}

function messagesOf(stage, channel, month, offset = 0, place) {
  return api.listMessages(inView({ stage, channel, month, place, limit: PAGE, offset })).then((r) => rowsOf(r, (next) =>
    messagesOf(stage, channel, month, next, place), `${stage}:${channel}:${place}:${month}`))
}

function rowsOf(r, next, key) {
  return [
    ...r.messages.map((m) => ({ key: `msg:${m.id}`, label: m.snippet || '(no text)', hint: day(m.received_at),
      pick: { kind: 'message', id: m.id } })),
    ...(r.next_offset != null ? [more(`more:${key}:${r.next_offset}`, () => next(r.next_offset))] : []),
  ]
}

// A Slack channel: its threads newest first (each with its date); a busy one is split by month first.
const BUSY = 100
function placeOf(stage, channel, place) {
  return api.listMessages(inView({ stage, channel, place, limit: PAGE })).then((r) => (r.total > BUSY
    ? Object.entries(r.months).map(([month, k]) => ({
      key: `month:${stage}:${channel}:${place}:${month}`, label: month, count: k,
      load: () => messagesOf(stage, channel, month, 0, place) }))
    : rowsOf(r, (next) => messagesOf(stage, channel, undefined, next, place), `${stage}:${channel}:${place}`)))
}

// Content: waiting to be processed (new, or sorted with facts not taken yet) and processed; then source and month.
const STAGES = [['waiting', 'Waiting to be processed'], ['processed', 'Processed'], ['noise', 'Noise']]

function noiseMonths() {                     // noise has no source level: months, then messages
  return api.listMessages(inView({ stage: 'noise' })).then((r) => Object.entries(r.months).map(([month, k]) => ({
    key: `month:noise:${month}`, label: month, count: k, load: () => messagesOf('noise', undefined, month),
  })))
}

function bySource(stage) {
  return api.listMessages(inView({ stage })).then((r) => Object.entries(r.channels).map(([channel, n]) => ({
    key: `channel:${stage}:${channel}`, label: nice(channel), count: n,
    load: () => api.listMessages(inView({ stage, channel })).then((c) => (Object.keys(c.places).length
      ? Object.entries(c.places).map(([place, k]) => ({                   // Slack: by channel
        key: `place:${stage}:${channel}:${place}`, label: place, count: k, load: () => placeOf(stage, channel, place) }))
      : Object.entries(c.months).map(([month, k]) => ({                   // anything else: by month
        key: `month:${stage}:${channel}:${month}`, label: month, count: k, load: () => messagesOf(stage, channel, month),
      })))),
  })))
}

function content() {
  return api.listMessages(inView()).then((r) => STAGES.map(([stage, label]) => ({
    key: `stage:${stage}`, label, count: r.stages[stage] || 0, load: () => (stage === 'noise' ? noiseMonths() : bySource(stage)),
  })))
}

// Waiting for you: decisions, unconfirmed claims (by thread), new accounts to confirm.
function waiting() {
  return Promise.all([api.pending(inView({ limit: 100 })), api.claimGroups(inView()), api.contexts()]).then(([p, g, c]) => [
    { key: 'w:decide', label: 'Decisions', count: p.totals?.open ?? p.proposals.length,
      load: () => Promise.resolve(p.proposals.map((x) => ({
        key: `item:${x.id}`, label: x.summary_line.replace(/^possible duplicate: /, ''),
        hint: x.kind === 'merge' ? 'same?' : nice(x.kind), pick: { kind: 'item', id: x.id } }))) },
    { key: 'w:claims', label: 'Unconfirmed claims', count: g.groups.reduce((n, x) => n + x.claims.length, 0),
      load: () => Promise.resolve(g.groups.map((x) => ({
        key: `claims:${x.key}`, label: x.title || x.key, hint: String(x.claims.length),
        pick: { kind: 'claims', id: x.key } }))) },
    { key: 'w:accounts', label: 'New accounts to confirm', count: c.to_confirm.length,
      load: () => Promise.resolve(c.to_confirm.map((x) => ({
        key: `account:${x.account}`, label: x.account, pick: { kind: 'account', id: x.account } }))) },
  ].filter((n) => n.count > 0))
}

function answers() {
  return api.listAnswers({ limit: 100 }).then((r) => r.answers.map((a) => ({
    key: `answer:${a.id}`, label: a.question, hint: day(a.created_at), pick: { kind: 'answer', id: a.id },
  })))
}

const ROOTS = [
  { key: 'waiting', label: 'Waiting for you', load: waiting, attention: true },
  { key: 'content', label: 'Content', load: content },
  { key: 'knowledge', label: 'Knowledge', load: knowledge },
  { key: 'answers', label: 'Answers', load: answers },
]

// ---------------------------------------------------------------- the tree
// Which branches are open is kept while the app is open, so leaving Home+ (or the page redrawing) does not fold
// the tree up; what is inside an open branch is loaded again each time it is shown.
const opened = new Set()

function Branch({ node, depth, selected, onPick }) {
  const [open, setOpen] = useState(() => opened.has(node.key))
  const reveal = useContext(Reveal)
  const row = useRef(null)
  useEffect(() => {                                 // the entry on the right lives under this branch: open it
    if (reveal.keys.has(node.key)) {
      opened.add(node.key)
      setOpen(true)
    }
  }, [reveal, node.key])
  const [kids, setKids] = useState(null)
  const [error, setError] = useState(null)
  const isSel = node.pick && selected === `${node.pick.kind}:${node.pick.id}`
  useEffect(() => { if (isSel) row.current?.scrollIntoView({ block: 'center' }) }, [isSel])
  const loadRef = useRef(node.load)                // the node object is rebuilt on redraws: load once per opening
  loadRef.current = node.load
  useEffect(() => {
    if (!open || !loadRef.current || node.more) return
    let live = true
    setKids(null); setError(null)
    loadRef.current().then((k) => live && setKids(k), (e) => live && setError(e))
    return () => { live = false }
  }, [open, node.key, node.more])

  const toggle = () => {
    if (node.pick) return onPick(node.pick)
    const next = !open
    if (next) opened.add(node.key)
    else opened.delete(node.key)
    setOpen(next)
  }
  const pad = { paddingLeft: `${depth * 14 + 6}px` }
  return (
    <li>
      <button type="button" ref={row} onClick={toggle} style={pad} data-testid={`tree-${node.key}`}
        className={cn('flex w-full items-center gap-1 rounded px-1.5 py-1 text-left text-sm hover:bg-secondary/70',
          isSel && 'bg-secondary font-medium', node.more && 'text-info')}>
        {node.load && !node.more
          ? (open ? <ChevronDown className="h-3.5 w-3.5 shrink-0" /> : <ChevronRight className="h-3.5 w-3.5 shrink-0" />)
          : <span className="w-3.5 shrink-0" />}
        <span className="truncate">{node.label}</span>
        {node.hint && <span className="ml-auto shrink-0 pl-2 text-xs text-muted-foreground">{node.hint}</span>}
        {node.count != null && (
          <Badge variant={node.attention && node.count ? 'accent' : 'outline'} className="ml-auto shrink-0 px-1 py-0 text-[10px]">{node.count}</Badge>
        )}
      </button>
      {open && !node.more && (
        <ul>
          {error && <li style={pad} className="px-2 text-xs text-destructive">{error.message}</li>}
          {!kids && !error && <li style={pad} className="px-2 py-1 text-xs text-muted-foreground">Loading…</li>}
          {kids && !kids.length && <li style={pad} className="px-6 py-1 text-xs text-muted-foreground">Nothing here yet.</li>}
          {kids && kids.map((k) => k.more
            ? <More key={k.key} node={k} depth={depth + 1} selected={selected} onPick={onPick} />
            : <Branch key={k.key} node={k} depth={depth + 1} selected={selected} onPick={onPick} />)}
        </ul>
      )}
    </li>
  )
}

// "Load more…": replaced by the next page of rows when clicked.
function More({ node, depth, selected, onPick }) {
  const [kids, setKids] = useState(null)
  if (kids) return kids.map((k) => k.more
    ? <More key={k.key} node={k} depth={depth} selected={selected} onPick={onPick} />
    : <Branch key={k.key} node={k} depth={depth} selected={selected} onPick={onPick} />)
  return (
    <li>
      <button type="button" style={{ paddingLeft: `${depth * 14 + 26}px` }} onClick={() => node.load().then(setKids)}
        className="w-full px-1.5 py-1 text-left text-sm text-info hover:underline">Load more…</button>
    </li>
  )
}

// D-058: secrets removed before saving (the kinds only, never the secret).
const secretsNote = (kinds) => `secrets removed: ${kinds.length}`

// ---------------------------------------------------------------- the right side
// Entries and messages: a display made for their kind, with the readable text and the raw record one click away.
const LOADERS = {
  entry: (id) => Promise.all([api.nodePage(id), api.nodeView(id)]).then(([p, v]) => ({
    title: p.name, sub: nice(p.type), type: p.type, display: <EntryDisplay view={v} />, readable: p.markdown, raw: v.entity,
    link: href('entry', id), linkLabel: 'Open the entry page' })),
  message: (id) => api.source(id).then((s) => ({
    title: s.channel === 'slack' && parseSlack(s.text).channel ? `#${parseSlack(s.text).channel}` : `${nice(s.channel)} message`,
    sub: [day(s.received_at), s.author?.name || s.author?.email,
      s.noise ? 'noise' : s.tier === 'archive' ? 'processed' : 'waiting to be processed',
      s.secrets_removed?.length && secretsNote(s.secrets_removed)]
      .filter(Boolean).join(' · '), display: <SourceDisplay s={s} />, readable: s.text, raw: s, noise: s.noise,
    link: href('message', id), linkLabel: 'Open the message page' })),
  answer: (id) => api.answer(id).then((a) => ({
    title: a.question, sub: day(a.created_at), readable: a.text ?? '', raw: a, link: href('answer', id),
    linkLabel: 'Open the answer page' })),
}

// A message sorted as noise: say so, and let the owner correct it or remove it.
function NoiseBar({ id, onChanged }) {
  const [busy, setBusy] = useState(false)
  const act = async (fn, msg) => {
    setBusy(true)
    try { await fn(); toast.success(msg); onChanged() } catch (e) { toast.error(e.message) } finally { setBusy(false) }
  }
  return (
    <div className="flex flex-wrap items-center gap-2 rounded-md border border-warning/50 bg-warning/10 p-3 text-sm" data-testid="noise-bar">
      <span>Sorted as <b>noise</b>: no facts were taken from it.</span>
      <div className="ml-auto flex gap-2">
        <Button size="sm" disabled={busy} data-testid="not-noise"
          onClick={() => act(() => api.notNoise(id, 'the owner said it is worth remembering (web)'),
            'Moved to sorted: your AI app will find its facts')}>Not noise: find its facts</Button>
        <Button size="sm" variant="secondary" disabled={busy} data-testid="remove-noise"
          onClick={() => act(() => api.removeMessage(id, 'noise, removed by the owner (web)'), 'Removed (undo on the message page)')}>
          Remove it</Button>
      </div>
    </div>
  )
}

function RawItem({ kind, id, onChanged, onLoaded }) {
  const [out, setOut] = useState(null)
  const [error, setError] = useState(null)
  const [view, setView] = useState('display')
  useEffect(() => {
    let live = true
    setOut(null); setError(null)
    LOADERS[kind](id).then((r) => { if (live) { setOut(r); onLoaded?.(kind, r) } }, (e) => live && setError(e))
    return () => { live = false }
  }, [kind, id, onLoaded])
  if (error) return <ErrorAlert error={error} />
  if (!out) return <Loading lines={8} />
  const views = [...(out.display ? [['display', 'Display']] : []), ['readable', 'Readable'], ['json', 'Raw JSON']]
  const shown = out.display || view !== 'display' ? view : 'readable'
  return (
    <div className="space-y-3" data-testid="raw-item">
      <div className="flex flex-wrap items-start gap-2">
        <div className="min-w-0">
          <h2 className="break-words text-lg font-semibold" data-testid="raw-title">{out.title}</h2>
          {out.sub && <p className="text-xs text-muted-foreground">{out.sub}</p>}
        </div>
        <div className="ml-auto flex items-center gap-1">
          {views.map(([v, label]) => (
            <Button key={v} size="sm" variant={shown === v ? 'secondary' : 'ghost'} className="h-7 px-2 text-xs"
              onClick={() => setView(v)} data-testid={`view-${v}`}>{label}</Button>
          ))}
          <a href={out.link} className="ml-1 inline-flex items-center gap-1 text-xs text-info hover:underline">
            {out.linkLabel} <ExternalLink className="h-3 w-3" />
          </a>
        </div>
      </div>
      {out.noise && <NoiseBar id={id} onChanged={onChanged} />}
      {shown === 'display' ? out.display : (
        <pre className="whitespace-pre-wrap break-words rounded-md border bg-muted/30 p-3 font-mono text-xs" data-testid="raw-body">
          {shown === 'readable' ? out.readable : JSON.stringify(out.raw, null, 2)}
        </pre>
      )}
    </div>
  )
}

// A group of unconfirmed claims, settled with the review page's own panel.
function Claims({ id, onDone }) {
  const [group, setGroup] = useState(undefined)
  useEffect(() => {
    let live = true
    api.claimGroups().then((g) => live && setGroup(g.groups.find((x) => x.key === id) || null), () => live && setGroup(null))
    return () => { live = false }
  }, [id])
  if (group === undefined) return <Loading lines={6} />
  if (!group) return <Empty>These claims are already settled.</Empty>
  return <ClaimsDetail group={group} onDone={onDone} />
}

// A new account (a Slack workspace, an email address): which part of life it belongs to.
function Account({ id, onDone }) {
  const [ctx, setCtx] = useState(null)
  const [pick, setPick] = useState('')
  const [name, setName] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(null)
  useEffect(() => {
    api.contexts().then((c) => {
      setCtx(c)
      const t = c.to_confirm.find((x) => x.account === id)
      const here = c.contexts.find((x) => x.id === t?.context)
      setPick(t?.context || 'personal')
      setName(here?.name || '')
    }, setError)
  }, [id])
  if (error) return <ErrorAlert error={error} />
  if (!ctx) return <Loading lines={4} />
  const t = ctx.to_confirm.find((x) => x.account === id)
  if (!t) return <Empty>This account is already confirmed.</Empty>
  const chosen = ctx.contexts.find((x) => x.id === pick)
  const save = async () => {
    setBusy(true)
    try {
      await api.contextChange({ context: pick, accounts: [id], confirm: true,
        name: pick === t.context && name.trim() && name.trim() !== chosen?.name ? name.trim() : null })
      toast.success('Confirmed')
      onDone()
    } catch (e) { setError(e) } finally { setBusy(false) }
  }
  return (
    <div className="space-y-3 rounded-md border p-4" data-testid="account-confirm">
      <h2 className="text-lg font-semibold">New account: {id}</h2>
      <p className="text-sm text-muted-foreground">
        Messages from this account were filed under <b>{ctx.contexts.find((x) => x.id === t.context)?.name || t.context}</b>
        {t.new_context ? ', a new part of your life made for it' : ''}. Is that right?
      </p>
      <label className="block text-sm">Belongs to
        <select value={pick} onChange={(e) => setPick(e.target.value)} data-testid="account-context"
          className="ml-2 h-8 rounded-md border bg-transparent px-2 text-sm">
          {ctx.contexts.filter((x) => !x.archived).map((x) => <option key={x.id} value={x.id}>{x.name}</option>)}
        </select>
      </label>
      {pick === t.context && t.new_context && (
        <label className="block text-sm">Name it
          <Input value={name} onChange={(e) => setName(e.target.value)} className="mt-1 max-w-sm" data-testid="account-name" />
        </label>
      )}
      <Button onClick={save} disabled={busy} data-testid="account-save">Confirm</Button>
    </div>
  )
}

// ---------------------------------------------------------------- the page
export default function HomePlusPage() {
  const { args } = useRoute()
  const [kind, id] = args
  const [width, setWidth] = useState(readWidth)
  const [rev, setRev] = useState(0)                 // bumped after a decision: the tree loads its counts again
  const [context, setContext] = useState(view.context)
  const [contexts, setContexts] = useState([])
  useEffect(() => { api.contexts().then((c) => setContexts(c.contexts.filter((x) => !x.archived)), () => null) }, [])
  const pickContext = (v) => {
    view.context = v
    try { localStorage.setItem(CONTEXT_KEY, v) } catch { /* kept for this visit only */ }
    setContext(v)
  }
  const [reveal, setReveal] = useState({ keys: new Set(), n: 0 })   // the tree path to the entry on the right
  const drag = useRef(null)
  const onLoaded = useCallback((k, r) => {          // an entry opened (from a card, a link, the address): show it in the tree
    if (k !== 'entry' || !r.type) return
    wanted = id
    setReveal((x) => ({ keys: new Set(pathTo(r.type)), n: x.n + 1 }))
  }, [id])
  const overview = useKb((s) => s.overview)
  const loadOverview = useKb((s) => s.loadOverview)
  const waitingCount = overview ? (overview.waiting?.total || 0) + (overview.unconfirmed_claims || 0)
    + (overview.contexts?.to_confirm || 0) : null
  const onChanged = useCallback(() => {          // the item changed in place (e.g. not noise): reload it and the tree
    setRev((r) => r + 1)
    loadOverview()
  }, [loadOverview])
  const onDone = useCallback(() => {
    setRev((r) => r + 1)
    loadOverview()
    navigate('homeplus')
  }, [loadOverview])

  const onPick = useCallback((p) => navigate('homeplus', p.kind, p.id), [])
  const startDrag = (e) => {
    drag.current = { x: e.clientX, w: width }
    e.currentTarget.setPointerCapture(e.pointerId)
  }
  const onDrag = (e) => {
    if (!drag.current) return
    setWidth(Math.min(MAX_W, Math.max(MIN_W, drag.current.w + e.clientX - drag.current.x)))
  }
  const endDrag = () => {
    if (!drag.current) return
    drag.current = null
    try { localStorage.setItem(WIDTH_KEY, String(width)) } catch { /* kept for this visit only */ }
  }

  return (
    <div className="space-y-2">
    <SyncStatus compact onChange={onChanged} />
    <div className="flex flex-col gap-4 md:h-[calc(100vh-8.5rem)] md:flex-row md:gap-0" data-testid="homeplus">
      <aside className="shrink-0 overflow-auto rounded-md border md:w-[var(--w)]" style={{ '--w': `${width}px` }}
        data-testid="tree">
        <div className="border-b p-1.5">
          <select key={contexts.length} value={context} onChange={(e) => pickContext(e.target.value)} data-testid="context-pick"
            title="Which part of your life to show" className="h-8 w-full rounded-md border bg-transparent px-2 text-sm">
            <option value="all">All contexts (not private)</option>
            {contexts.filter((c) => !c.parent).flatMap((w) => [w, ...contexts.filter((c) => c.parent === w.id)]).map((c) => (
              <option key={c.id} value={c.id}>{c.parent ? '\u00a0\u00a0\u00a0↳ ' : ''}{c.name}{c.private ? ' (private)' : ''}</option>))}
          </select>
        </div>
        <Reveal.Provider value={reveal}>
          <ul className="p-1.5">
            {ROOTS.map((r) => <Branch key={`${r.key}:${rev}:${context}`} depth={0} selected={kind && id ? `${kind}:${id}` : null}
              node={r.key === 'waiting' ? { ...r, count: waitingCount } : r} onPick={onPick} />)}
          </ul>
        </Reveal.Provider>
      </aside>
      <div role="separator" aria-orientation="vertical" title="Drag to resize" data-testid="resize"
        onPointerDown={startDrag} onPointerMove={onDrag} onPointerUp={endDrag} onPointerCancel={endDrag}
        className="hidden w-2 shrink-0 cursor-col-resize items-center justify-center md:flex">
        <div className="h-10 w-1 rounded bg-border" />
      </div>
      <section className="min-w-0 flex-1 overflow-auto rounded-md border p-4">
        {!(kind && id) ? (
          <Empty>Pick something on the left: open Waiting for you, Content, Knowledge or Answers and click down to an item.</Empty>
        ) : kind === 'item' ? <ItemDetail key={id} id={id} onDone={onDone} />
          : kind === 'claims' ? <Claims key={id} id={id} onDone={onDone} />
          : kind === 'account' ? <Account key={id} id={id} onDone={onDone} />
          : LOADERS[kind] ? <RawItem key={`${kind}:${id}:${rev}`} kind={kind} id={id} onChanged={onChanged} onLoaded={onLoaded} />
          : <Empty>Unknown item.</Empty>}
      </section>
    </div>
    </div>
  )
}
