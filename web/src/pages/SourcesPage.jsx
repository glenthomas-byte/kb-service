// Sources (D-053): what the owner wants pulled into memory — Slack channels, Gmail, calendars, or anything else in
// plain words — each with how far back to start (everything by default), paused or not, and where it reached.
// Running `/memsync` in any AI app pulls them all and processes what was pulled; the Stop button (or /memstop)
// stops a running sync. Server sign-ins are placeholders only: nothing is stored. Shown as the Connectors tab
// (owner 2026-11-30); the API keeps the name sources. Address: #/connectors.
// Contexts (D-055) are managed here too: the owner's parts of life (work, home, a private matter); every connector
// belongs to one, and what it brings is filed there. Never-store rules (D-059) sit by level, below the contexts.
import { useCallback, useEffect, useState } from 'react'
import { toast } from 'sonner'
import { Pause, Play, Plus, Trash2 } from 'lucide-react'
import { api } from '@/lib/api'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { cn } from '@/lib/utils'
import { Empty, ErrorAlert, Loading, Section } from '@/components/kb'
import { SyncStatus } from '@/components/sync'
import { NeverStore } from '@/components/neverstore'

const when = (iso) => (iso ? new Date(iso).toLocaleString() : 'never')
const TYPES = { slack: 'Slack', gmail: 'Gmail', calendar: 'Calendar', general: 'Other (in plain words)' }
// The fields each type's form shows: [setting, label, placeholder, is a list]
const FIELDS = {
  slack: [['workspace', 'Workspace', 'acme.slack.com'], ['channels', 'Channels', '#cdm_support, #pricing', true]],
  gmail: [['account', 'Email address', 'me@acme.com'], ['labels', 'Labels (empty: inbox)', 'Work, Clients', true],
    ['query', 'Extra Gmail search', 'from:boss@acme.com'], ['skip', 'Leave out', 'newsletters, notifications, receipts', true]],
  calendar: [['account', 'Calendar account', 'me@acme.com'], ['calendars', 'Calendars (empty: main one)', 'Work', true]],
  general: [['what', 'What to read', 'issues and comments in Jira project CDM'], ['label', 'Source label', 'jira']],
}
const listOf = (s) => s.split(',').map((x) => x.trim()).filter(Boolean)

// ---------------------------------------------------------------- one source: add or edit
function SourceForm({ initial, contexts, onSaved, onCancel }) {
  const editing = !!initial
  const [type, setType] = useState(initial?.type || 'slack')
  const [context, setContext] = useState(initial?.context || (contexts.length === 1 ? contexts[0].id : ''))
  const [name, setName] = useState(initial?.name || '')
  const [vals, setVals] = useState(() => Object.fromEntries(Object.entries(initial?.settings || {})
    .map(([k, v]) => [k, Array.isArray(v) ? v.join(', ') : v ?? ''])))
  const [all, setAll] = useState(!initial || initial.start === 'all')
  const [date, setDate] = useState(initial && initial.start !== 'all' ? initial.start : '')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(null)
  const save = async () => {
    setBusy(true); setError(null)
    const settings = Object.fromEntries(FIELDS[type].map(([k, , , isList]) =>
      [k, isList ? listOf(vals[k] || '') : (vals[k] || '').trim() || null]))
    try {
      await api.sourceChange(editing
        ? { action: 'update', id: initial.id, name, settings, start: all ? 'all' : date, context }
        : { action: 'add', type, name, settings, start: all ? 'all' : date, context })
      toast.success(editing ? 'Saved' : 'Connector added')
      onSaved()
    } catch (e) { setError(e) } finally { setBusy(false) }
  }
  return (
    <div className="space-y-3" data-testid="source-form">
      {!editing && (
        <label className="block text-sm">Type
          <select value={type} onChange={(e) => { setType(e.target.value); setVals({}) }} data-testid="source-type"
            className="ml-2 h-8 rounded-md border bg-transparent px-2 text-sm">
            {Object.entries(TYPES).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
          </select>
        </label>
      )}
      <label className="block text-sm">Name
        <Input value={name} onChange={(e) => setName(e.target.value)} placeholder="e.g. Work Slack" className="mt-1" data-testid="source-name" />
      </label>
      <label className="block text-sm">Context <span className="text-xs text-muted-foreground">(everything it brings is filed there)</span>
        <select value={context} onChange={(e) => setContext(e.target.value)} data-testid="source-context"
          className="ml-2 h-8 rounded-md border bg-transparent px-2 text-sm">
          <option value="" disabled>choose…</option>
          {ordered(contexts).map((c) => <option key={c.id} value={c.id}>{labelOf(contexts, c)}{c.private ? ' (private)' : ''}</option>)}
        </select>
      </label>
      {FIELDS[type].map(([k, label, ph]) => (
        <label key={k} className="block text-sm">{label}
          <Input value={vals[k] || ''} placeholder={ph} className="mt-1" data-testid={`source-${k}`}
            onChange={(e) => setVals({ ...vals, [k]: e.target.value })} />
        </label>
      ))}
      <div className="flex flex-wrap items-center gap-3 text-sm">
        <span>First pull goes back to</span>
        <label className="flex items-center gap-1"><input type="radio" checked={all} onChange={() => setAll(true)} /> everything</label>
        <label className="flex items-center gap-1"><input type="radio" checked={!all} onChange={() => setAll(false)} /> a date</label>
        {!all && <Input type="date" value={date} onChange={(e) => setDate(e.target.value)} className="h-8 w-40" data-testid="source-date" />}
      </div>
      <ServerAccess />
      {error && <ErrorAlert error={error} />}
      <div className="flex gap-2">
        <Button onClick={save} disabled={busy || !name.trim() || !context || (!all && !date)} data-testid="source-save">{editing ? 'Save' : 'Add connector'}</Button>
        <Button variant="ghost" onClick={onCancel}>Cancel</Button>
      </div>
    </div>
  )
}

// The placeholder for sign-ins (D-053 item 5): shown, not usable, nothing stored.
function ServerAccess() {
  return (
    <div className="rounded-md border border-dashed p-2 text-xs text-muted-foreground" data-testid="server-access">
      <b>Server access:</b> not connected. Only needed later, for scheduled runs on a server; <code>/memsync</code> from
      an AI app uses that app&apos;s own connections.
    </div>
  )
}

function Settings({ s }) {
  const parts = Object.entries(s.settings || {}).filter(([, v]) => (Array.isArray(v) ? v.length : v))
  return (
    <dl className="space-y-0.5 text-sm">
      {parts.map(([k, v]) => (
        <div key={k} className="flex gap-2"><dt className="w-24 shrink-0 text-muted-foreground">{k}</dt>
          <dd className="min-w-0 break-words">{Array.isArray(v) ? v.join(', ') : v}</dd></div>
      ))}
      <div className="flex gap-2"><dt className="w-24 shrink-0 text-muted-foreground">starts</dt>
        <dd>{s.start === 'all' ? 'everything' : `from ${s.start}`}</dd></div>
      <div className="flex gap-2"><dt className="w-24 shrink-0 text-muted-foreground">last pulled</dt>
        <dd>{when(s.last_pulled_at)}</dd></div>
      {Object.keys(s.positions || {}).length > 0 && (
        <div className="flex gap-2"><dt className="w-24 shrink-0 text-muted-foreground">reached</dt>
          <dd className="min-w-0 break-words font-mono text-xs">{Object.entries(s.positions).map(([k, v]) => `${k}: ${v}`).join(' · ')}</dd></div>
      )}
    </dl>
  )
}

// ---------------------------------------------------------------- routing rules (D-056)
const RULE_LABELS = { from: 'from', to: 'to / cc', label: 'label', channel: 'channel', subject: 'subject has', text: 'text has' }

function Rules({ s, contexts, onChanged }) {
  const [adding, setAdding] = useState(false)
  const [when, setWhen] = useState({})
  const [target, setTarget] = useState('')
  const act = async (body, msg) => {
    try {
      const r = await api.sourceChange({ id: s.id, ...body })
      toast.success(r.applied ? `Checked ${r.applied.checked}, re-filed ${r.applied.refiled}` : msg)
      onChanged()
      return true
    } catch (e) { toast.error(e.message, { description: e.hint }); return false }
  }
  const save = async () => {
    const rule = { context: target, when: Object.fromEntries(Object.entries(when).map(([k, v]) => [k, listOf(v)]).filter(([, v]) => v.length)) }
    if (await act({ action: 'rule_add', rule }, 'Rule added')) { setAdding(false); setWhen({}); setTarget('') }
  }
  const name = (id) => { const c = contexts.find((x) => x.id === id); return c ? labelOf(contexts, c) : id }
  return (
    <div className="space-y-1.5 rounded-md bg-muted/30 p-2 text-sm" data-testid="rules">
      <div className="flex items-center gap-2 text-xs font-semibold uppercase tracking-wide text-muted-foreground">
        Routing rules <span className="font-normal normal-case">(first match wins; otherwise {name(s.context) || 'its context'})</span>
      </div>
      {s.rules.map((r, i) => (
        <div key={r.id} className="flex flex-wrap items-center gap-1.5" data-testid="rule">
          <span className="text-xs text-muted-foreground">{i + 1}.</span>
          {Object.entries(r.when).map(([k, v]) => (
            <Badge key={k} variant="outline" className="font-normal">{RULE_LABELS[k] || k}: {v.join(' or ')}</Badge>
          ))}
          <span>→ <b>{name(r.context)}</b></span>
          <div className="ml-auto flex gap-0.5">
            <Button size="sm" variant="ghost" className="h-6 px-1" disabled={i === 0} onClick={() => act({ action: 'rule_up', rule_id: r.id }, 'Moved')}>↑</Button>
            <Button size="sm" variant="ghost" className="h-6 px-1" disabled={i === s.rules.length - 1} onClick={() => act({ action: 'rule_down', rule_id: r.id }, 'Moved')}>↓</Button>
            <Button size="sm" variant="ghost" className="h-6 px-1" onClick={() => act({ action: 'rule_remove', rule_id: r.id }, 'Rule removed')}><Trash2 className="h-3 w-3" /></Button>
          </div>
        </div>
      ))}
      {adding ? (
        <div className="space-y-1.5 rounded-md border bg-background p-2" data-testid="rule-form">
          <p className="text-xs text-muted-foreground">Fill in one or more; every one filled must hold (any of its values, comma-separated).</p>
          <div className="grid gap-1.5 sm:grid-cols-2">
            {Object.entries(RULE_LABELS).map(([k, l]) => (
              <label key={k} className="text-xs">{l}
                <Input value={when[k] || ''} onChange={(e) => setWhen({ ...when, [k]: e.target.value })} className="mt-0.5 h-8"
                  placeholder={{ from: 'lawyer@smithlaw.com, @smithlaw.com', to: 'me@home.com', label: 'Divorce', channel: '#legal',
                    subject: 'mediation, custody', text: 'settlement' }[k]} data-testid={`rule-${k}`} />
              </label>
            ))}
          </div>
          <label className="block text-xs">file under
            <select value={target} onChange={(e) => setTarget(e.target.value)} data-testid="rule-context"
              className="ml-2 h-8 rounded-md border bg-transparent px-2 text-sm">
              <option value="" disabled>choose…</option>
              {ordered(contexts).map((c) => <option key={c.id} value={c.id}>{labelOf(contexts, c)}{c.private ? ' (private)' : ''}</option>)}
            </select>
          </label>
          <div className="flex gap-2">
            <Button size="sm" onClick={save} disabled={!target || !Object.values(when).some((v) => v.trim())} data-testid="rule-save">Add rule</Button>
            <Button size="sm" variant="ghost" onClick={() => setAdding(false)}>Cancel</Button>
          </div>
        </div>
      ) : (
        <div className="flex flex-wrap gap-2">
          <Button size="sm" variant="ghost" className="h-7" onClick={() => setAdding(true)} data-testid="rule-add"><Plus className="h-3 w-3" /> Add a rule</Button>
          {s.rules.length > 0 && (
            <Button size="sm" variant="ghost" className="h-7" data-testid="rules-apply" title="Re-file what this connector already brought"
              onClick={() => act({ action: 'apply_rules' }, 'Applied')}>Apply to stored messages</Button>
          )}
        </div>
      )}
    </div>
  )
}

// ---------------------------------------------------------------- the owner's contexts (D-055)
// Walls first, each followed by its compartments (D-056: one level).
const ordered = (cx) => cx.filter((c) => !c.parent).flatMap((w) => [w, ...cx.filter((c) => c.parent === w.id)])
const labelOf = (cx, c) => (c.parent ? `${cx.find((w) => w.id === c.parent)?.name || c.parent} › ${c.name}` : c.name)

function Contexts({ contexts, sources, onChanged }) {
  const [name, setName] = useState('')
  const [under, setUnder] = useState(null)
  const [subName, setSubName] = useState('')
  const [renaming, setRenaming] = useState(null)
  const [newName, setNewName] = useState('')
  const [joining, setJoining] = useState(null)
  const act = async (body, msg) => {
    try { await api.contextChange(body); toast.success(msg); onChanged() } catch (e) { toast.error(e.message) }
  }
  const count = (id) => sources.filter((s) => s.context === id).length
  return (
    <div className="space-y-2" data-testid="context-list">
      {ordered(contexts).map((c) => (
        <div key={c.id} className={cn('flex flex-wrap items-center gap-2 rounded-md border p-2 text-sm', c.parent && 'ml-6 border-dashed')}
          data-testid={`context-${c.id}`}>
          {renaming === c.id ? (
            <>
              <Input value={newName} onChange={(e) => setNewName(e.target.value)} className="h-8 w-56" data-testid="context-rename-input" />
              <Button size="sm" onClick={() => { act({ context: c.id, name: newName.trim() }, 'Renamed'); setRenaming(null) }}
                disabled={!newName.trim()}>Save</Button>
              <Button size="sm" variant="ghost" onClick={() => setRenaming(null)}>Cancel</Button>
            </>
          ) : (
            <>
              <span className="font-medium">{c.parent ? '↳ ' : ''}{c.name}</span>
              {c.parent && <Badge variant="outline">compartment</Badge>}
              {c.default && <Badge variant="outline">default</Badge>}
              {c.private && <Badge variant="warning">private</Badge>}
              {c.archived && <Badge variant="secondary">archived</Badge>}
              <span className="text-xs text-muted-foreground">{count(c.id)} connector{count(c.id) === 1 ? '' : 's'}
                {c.accounts.length > 0 && ` · ${c.accounts.length} account${c.accounts.length === 1 ? '' : 's'}`}</span>
              <div className="ml-auto flex flex-wrap gap-1">
                {!c.parent && (under === c.id ? (
                  <span className="flex gap-1">
                    <Input autoFocus value={subName} onChange={(e) => setSubName(e.target.value)} placeholder="e.g. Divorce"
                      className="h-8 w-40" data-testid="compartment-name" />
                    <Button size="sm" disabled={!subName.trim()} data-testid="compartment-save"
                      onClick={() => { act({ new: true, name: subName.trim(), parent: c.id, confirm: true }, 'Compartment added'); setUnder(null); setSubName('') }}>
                      Add</Button>
                  </span>
                ) : (
                  <Button size="sm" variant="ghost" data-testid="compartment-add" onClick={() => setUnder(c.id)}>
                    <Plus className="h-3 w-3" /> Compartment</Button>
                ))}
                <Button size="sm" variant="ghost" onClick={() => { setRenaming(c.id); setNewName(c.name) }}>Rename</Button>
                {!c.default && (
                  <Button size="sm" variant="ghost" data-testid="context-private"
                    onClick={() => act({ context: c.id, private: !c.private }, c.private ? 'Not private' : 'Private: left out unless named')}>
                    {c.private ? 'Not private' : 'Make private'}</Button>
                )}
                {!c.default && (
                  <Button size="sm" variant="ghost" onClick={() => act({ context: c.id, archived: !c.archived }, c.archived ? 'Brought back' : 'Archived')}>
                    {c.archived ? 'Bring back' : 'Archive'}</Button>
                )}
                {!c.default && (joining === c.id ? (
                  <select autoFocus defaultValue="" data-testid="context-join-into" className="h-8 rounded-md border bg-transparent px-2 text-sm"
                    onChange={(e) => { if (e.target.value) act({ context: c.id, join: e.target.value }, `Joined into ${e.target.value}`); setJoining(null) }}>
                    <option value="" disabled>join into…</option>
                    {ordered(contexts).filter((o) => o.id !== c.id).map((o) => <option key={o.id} value={o.id}>{labelOf(contexts, o)}</option>)}
                  </select>
                ) : (
                  <Button size="sm" variant="ghost" data-testid="context-join" onClick={() => setJoining(c.id)}>Join into…</Button>
                ))}
                {!c.default && (
                  <Button size="sm" variant="ghost" data-testid="context-remove" title="Only when it holds nothing"
                    onClick={() => act({ context: c.id, remove: true }, 'Removed')}><Trash2 className="h-3 w-3" /></Button>
                )}
              </div>
            </>
          )}
        </div>
      ))}
      <div className="flex gap-2">
        <Input value={name} onChange={(e) => setName(e.target.value)} placeholder="New context, e.g. Ibotta or Divorce"
          className="h-8 max-w-xs" data-testid="context-new-name" />
        <Button size="sm" disabled={!name.trim()} data-testid="context-add"
          onClick={() => { act({ new: true, name: name.trim(), confirm: true }, 'Context added'); setName('') }}>
          <Plus className="h-4 w-4" /> Add context</Button>
      </div>
    </div>
  )
}

export default function SourcesPage() {
  const [out, setOut] = useState(null)
  const [error, setError] = useState(null)
  const [adding, setAdding] = useState(false)
  const [editing, setEditing] = useState(null)
  const [cx, setCx] = useState(null)
  const load = useCallback(() => Promise.all([api.sources(), api.contexts()])
    .then(([r, c]) => { setOut(r); setCx(c.contexts); setError(null) }, setError), [])
  useEffect(() => { load() }, [load])
  const act = async (body, msg) => {
    try { await api.sourceChange(body); toast.success(msg); load() } catch (e) { toast.error(e.message) }
  }
  if (error) return <ErrorAlert error={error} />
  if (!out || !cx) return <Loading lines={6} />
  const choosable = cx.filter((c) => !c.archived)
  const nameOf = (id) => { const c = cx.find((x) => x.id === id); return c ? labelOf(cx, c) : id }
  return (
    <div className="space-y-4">
      <Section title="Sync"><SyncStatus onChange={load} /></Section>
      <Section title={`Contexts (${cx.length})`}><Contexts contexts={cx} sources={out.sources} onChanged={load} /></Section>
      <Section title="Never store"><NeverStore key={cx.map((c) => c.id + c.name).join()} /></Section>
      <Section title={`Connectors (${out.sources.length})`} right={!adding && (
        <Button size="sm" onClick={() => { setAdding(true); setEditing(null) }} data-testid="source-add"><Plus className="h-4 w-4" /> Add a connector</Button>)}>
        <div className="space-y-3" data-testid="source-list">
          {adding && <div className="rounded-md border p-3"><SourceForm contexts={choosable} onSaved={() => { setAdding(false); load() }} onCancel={() => setAdding(false)} /></div>}
          {!out.sources.length && !adding && <Empty>No connectors yet. Add the Slack channels, inboxes and calendars the memory should pull.</Empty>}
          {out.sources.map((s) => (
            <div key={s.id} className="rounded-md border p-3" data-testid={`source-${s.name}`}>
              {editing === s.id ? (
                <SourceForm initial={s} contexts={choosable} onSaved={() => { setEditing(null); load() }} onCancel={() => setEditing(null)} />
              ) : (
                <div className="space-y-2">
                  <div className="flex flex-wrap items-center gap-2">
                    <Badge variant="outline">{TYPES[s.type]}</Badge>
                    <span className="font-medium">{s.name}</span>
                    {s.context ? <Badge variant="secondary" data-testid="source-context-badge">{nameOf(s.context)}</Badge>
                      : <Badge variant="warning">no context: edit to choose one</Badge>}
                    {s.paused && <Badge variant="warning">paused</Badge>}
                    <div className="ml-auto flex gap-1">
                      <Button size="sm" variant="ghost" onClick={() => { setEditing(s.id); setAdding(false) }}>Edit</Button>
                      <Button size="sm" variant="ghost" data-testid="source-pause"
                        onClick={() => act({ action: s.paused ? 'resume' : 'pause', id: s.id }, s.paused ? 'Resumed' : 'Paused')}>
                        {s.paused ? <><Play className="h-3 w-3" /> Resume</> : <><Pause className="h-3 w-3" /> Pause</>}
                      </Button>
                      <Button size="sm" variant="ghost" data-testid="source-remove"
                        onClick={() => act({ action: 'remove', id: s.id }, 'Removed')}><Trash2 className="h-3 w-3" /></Button>
                    </div>
                  </div>
                  <Settings s={s} />
                  <Rules s={s} contexts={choosable} onChanged={load} />
                  <ServerAccess />
                </div>
              )}
            </div>
          ))}
        </div>
      </Section>
    </div>
  )
}
