// Never store (D-059): the owner's rules for messages dropped before saving. Shown on the Connectors page, by level:
// Everywhere, then each context with its compartments. Every rule needs a level, chosen by the owner (never a
// default). Starter lists are offered, off until switched on; "Try it" shows how many stored messages a rule would
// have caught (reads only). AI apps can only suggest rules (they arrive in the review list).
import { useCallback, useEffect, useState } from 'react'
import { toast } from 'sonner'
import { Pencil, Plus, Trash2 } from 'lucide-react'
import { api } from '@/lib/api'
import { href } from '@/lib/route'
import { cn } from '@/lib/utils'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { ErrorAlert, Loading } from '@/components/kb'

const LABELS = { from: 'From', to: 'To', label: 'Gmail label', channel: 'Slack channel', subject: 'Subject has', text: 'Text has' }
const HINTS = { from: 'hr@acme.com, @clinic.com', to: 'benefits@acme.com', label: 'Personal/HR', channel: '#hr-private',
  subject: 'performance review', text: 'medical leave, my diagnosis' }
const listOf = (s) => s.split(',').map((x) => x.trim()).filter(Boolean)
const day = (iso) => (iso ? new Date(iso).toLocaleDateString() : null)
const conditions = (when) => Object.entries(when).map(([k, v]) => [k, listOf(v)]).filter(([, v]) => v.length)

function RuleForm({ levels, initial, onSaved, onCancel }) {
  const [name, setName] = useState(initial?.name || '')
  const [level, setLevel] = useState(initial?.level || '')
  const [when, setWhen] = useState(() => Object.fromEntries(Object.entries(initial?.when || {}).map(([k, v]) => [k, v.join(', ')])))
  const [tried, setTried] = useState(null)
  const [error, setError] = useState(null)
  const [busy, setBusy] = useState(false)
  const body = () => ({ name: name.trim(), level, when: Object.fromEntries(conditions(when)) })
  const ready = name.trim() && level && conditions(when).length > 0
  useEffect(() => { setTried(null) }, [level, when])
  const tryIt = async () => {
    setError(null); setBusy(true)
    try { setTried(await api.neverTry({ level, when: body().when })) } catch (e) { setError(e) } finally { setBusy(false) }
  }
  const save = async () => {
    setError(null); setBusy(true)
    try {
      if (initial?.id) await api.neverChange(initial.id, body())
      else await api.neverAdd({ ...body(), starter: initial?.starter || null })
      toast.success(initial?.id ? 'Rule changed' : 'Rule on: matching messages will not be stored')
      onSaved()
    } catch (e) { setError(e) } finally { setBusy(false) }
  }
  return (
    <div className="space-y-2 rounded-md border bg-background p-3 text-sm" data-testid="never-form">
      <label className="block text-xs">Name
        <Input value={name} onChange={(e) => setName(e.target.value)} placeholder="e.g. HR" className="mt-0.5 h-8 w-64"
          data-testid="never-form-name" />
      </label>
      <p className="text-xs text-muted-foreground">Fill in one or more; every one filled must hold (any of its values, comma-separated).
        Words and phrases match whole, ignoring capitals.</p>
      <div className="grid gap-1.5 sm:grid-cols-2">
        {Object.entries(LABELS).map(([k, l]) => (
          <label key={k} className="text-xs">{l}
            <Input value={when[k] || ''} onChange={(e) => setWhen({ ...when, [k]: e.target.value })} placeholder={HINTS[k]}
              className="mt-0.5 h-8" data-testid={`never-form-${k}`} />
          </label>
        ))}
      </div>
      <label className="block text-xs">Applies to
        <select value={level} onChange={(e) => setLevel(e.target.value)} data-testid="never-form-level"
          className="ml-2 h-8 rounded-md border bg-transparent px-2 text-sm">
          <option value="" disabled>choose…</option>
          {levels.map((l) => (
            <option key={l.id} value={l.id}>{l.compartment ? '  ↳ ' : ''}{l.label}{l.id === 'everywhere' ? ' (every context)' : ''}</option>
          ))}
        </select>
      </label>
      {tried && (
        <div className="rounded-md bg-muted/40 p-2 text-xs" data-testid="never-tried">
          <p>Would have caught <b>{tried.matched}</b> of the {tried.checked} messages already stored there.
            {tried.matched > 0 && ' They stay stored: a rule only stops new messages.'}</p>
          {tried.examples.length > 0 && (
            <ul className="mt-1 list-disc pl-5">
              {tried.examples.map((x) => (
                <li key={x.source_id}><a className="text-info hover:underline" href={href('message', x.source_id)}>{x.line}</a>
                  <span className="text-muted-foreground"> · {day(x.received_at)}</span></li>
              ))}
            </ul>
          )}
          {tried.note && <p className="mt-1 text-muted-foreground">{tried.note}</p>}
        </div>
      )}
      <ErrorAlert error={error} />
      <div className="flex flex-wrap gap-2">
        <Button size="sm" variant="outline" onClick={tryIt} disabled={busy || !level || !conditions(when).length}
          data-testid="never-form-try">Try it</Button>
        <Button size="sm" onClick={save} disabled={busy || !ready} data-testid="never-form-save">
          {initial?.id ? 'Save' : 'Switch on'}</Button>
        <Button size="sm" variant="ghost" onClick={onCancel}>Cancel</Button>
      </div>
    </div>
  )
}

function RuleRow({ r, levels, onChanged }) {
  const [editing, setEditing] = useState(false)
  const remove = async () => {
    if (!window.confirm(`Remove the rule "${r.name}"? Matching messages will be stored again from now on.`)) return
    try { await api.neverRemove(r.id); toast.success('Rule removed'); onChanged() } catch (e) { toast.error(e.message) }
  }
  if (editing) return <RuleForm levels={levels} initial={r} onSaved={() => { setEditing(false); onChanged() }} onCancel={() => setEditing(false)} />
  return (
    <div className="flex flex-wrap items-center gap-1.5 text-sm" data-testid="never-rule">
      <span className="font-medium">{r.name}</span>
      {Object.entries(r.when).map(([k, v]) => (
        <Badge key={k} variant="outline" className="font-normal">{LABELS[k] || k}: {v.join(' or ')}</Badge>
      ))}
      <span className="text-xs text-muted-foreground">
        dropped {r.dropped}{r.last_matched && ` · last ${day(r.last_matched)}`}
        {r.created_by !== 'owner' && ` · ${r.created_by}`}
      </span>
      <span className="ml-auto flex gap-0.5">
        <Button size="sm" variant="ghost" className="h-6 px-1" title="Edit" onClick={() => setEditing(true)} data-testid="never-edit">
          <Pencil className="h-3 w-3" /></Button>
        <Button size="sm" variant="ghost" className="h-6 px-1" title="Remove" onClick={remove} data-testid="never-remove">
          <Trash2 className="h-3 w-3" /></Button>
      </span>
    </div>
  )
}

export function NeverStore() {
  const [data, setData] = useState(null)
  const [error, setError] = useState(null)
  const [form, setForm] = useState(null)            // null, or the initial values of a new rule
  const load = useCallback(() => api.neverRules().then(setData, setError), [])
  useEffect(() => { load() }, [load])
  if (error) return <ErrorAlert error={error} />
  if (!data) return <Loading lines={3} />
  const done = () => { setForm(null); load() }
  return (
    <div className="space-y-3" data-testid="never-store">
      <p className="text-xs text-muted-foreground">Messages matching a rule are dropped before saving: nothing of them is kept,
        only a count. A rule covers the level it is on — Everywhere, a context with its compartments, or one compartment.
        Messages already stored are not changed. AI apps can suggest rules; they wait in your review list.</p>
      {data.levels.map((l) => {
        const mine = data.rules.filter((r) => r.level === l.id)
        return (
          <div key={l.id} className={cn('space-y-1.5 rounded-md border p-2', l.compartment && 'ml-6 border-dashed')}
            data-testid={`never-level-${l.id}`}>
            <div className="flex items-center gap-2 text-sm">
              <span className="font-medium">{l.compartment ? '↳ ' : ''}{l.label}</span>
              {l.id === 'everywhere' && <span className="text-xs text-muted-foreground">every context, including new ones</span>}
              <Button size="sm" variant="ghost" className="ml-auto h-7" onClick={() => setForm({ level: l.id })}
                data-testid={`never-add-${l.id}`}><Plus className="h-3 w-3" /> Add a rule</Button>
            </div>
            {mine.map((r) => <RuleRow key={r.id} r={r} levels={data.levels} onChanged={load} />)}
          </div>
        )
      })}
      <div className="space-y-1.5 rounded-md bg-muted/30 p-2 text-sm" data-testid="never-starters">
        <div className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">Starter lists
          <span className="font-normal normal-case"> (off until you switch one on; edit the phrases first if you like)</span></div>
        {data.starters.map((s) => (
          <div key={s.id} className="flex flex-wrap items-center gap-2" data-testid={`never-starter-${s.id}`}>
            <span className="font-medium">{s.name}</span>
            <span className="text-xs text-muted-foreground">{s.description} · {s.when.text.length} phrases
              {s.on_at.length > 0 && ` · on in ${s.on_at.map((x) => data.levels.find((l) => l.id === x)?.label || x).join(', ')}`}</span>
            <Button size="sm" variant="ghost" className="ml-auto h-7" data-testid={`never-use-${s.id}`}
              onClick={() => setForm({ name: s.name, when: s.when, starter: s.id })}>Use…</Button>
          </div>
        ))}
      </div>
      {form && <RuleForm key={JSON.stringify(form)} levels={data.levels} initial={form} onSaved={done} onCancel={() => setForm(null)} />}
    </div>
  )
}
