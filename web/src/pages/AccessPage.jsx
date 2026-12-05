// Access (D-057 step 5): who and what can reach this memory. Address: #/access.
// - Connected AI apps (Claude Code, claude.ai…), connected by signing in: their contexts, when connected and last
//   used; change contexts (from the app's next request) or disconnect (its keys stop at once).
// - Program keys for scripts and a future worker: made here with a name, contexts and an expiry; the key is shown
//   once and kept only as a fingerprint; revoke.
// - Invites (owners only): who may sign in with Google.
import { useCallback, useEffect, useState } from 'react'
import { toast } from 'sonner'
import { Copy, KeyRound, Plus, Trash2, UserPlus } from 'lucide-react'
import { api } from '@/lib/api'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Empty, ErrorAlert, Loading, Section } from '@/components/kb'

const when = (iso) => (iso ? new Date(iso).toLocaleString() : 'never')
const DAYS = [[30, '30 days'], [90, '90 days'], [365, '1 year'], [0, 'never']]

function ContextBadges({ ids, contexts }) {
  if (ids == null) return <Badge variant="outline">every context</Badge>
  const label = (id) => contexts.find((c) => c.id === id)?.label || id
  return <span className="flex flex-wrap gap-1">{ids.map((id) => <Badge key={id} variant="secondary">{label(id)}</Badge>)}</span>
}

// The same checkboxes as the consent page: a compartment indented under its context, private ones marked.
function ContextPicker({ contexts, value, onChange, testid }) {
  const flip = (id) => onChange(value.includes(id) ? value.filter((x) => x !== id) : [...value, id])
  return (
    <div className="space-y-1" data-testid={testid}>
      {contexts.map((c) => (
        <label key={c.id} className={`flex items-center gap-2 text-sm ${c.compartment ? 'pl-6' : ''}`}>
          <input type="checkbox" checked={value.includes(c.id)} onChange={() => flip(c.id)} value={c.id} />
          {c.label}{c.private && <span className="text-xs text-muted-foreground">(private)</span>}
        </label>
      ))}
    </div>
  )
}

const defaults = (contexts) => contexts.filter((c) => !c.private).map((c) => c.id)

// ---------------------------------------------------------------- connected apps
function AppRow({ app, contexts, onChanged }) {
  const [editing, setEditing] = useState(false)
  const [picked, setPicked] = useState(app.contexts)
  const [error, setError] = useState(null)
  const save = async () => {
    setError(null)
    try {
      onChanged(await api.appContexts(app.id, picked))
      setEditing(false)
      toast.success(`${app.name} now uses the ticked contexts`)
    } catch (e) { setError(e) }
  }
  const disconnect = async () => {
    if (!window.confirm(`Disconnect ${app.name}? It stops at once and has to be connected again.`)) return
    try {
      onChanged(await api.appRevoke(app.id))
      toast.success(`${app.name} disconnected`)
    } catch (e) { setError(e) }
  }
  return (
    <div className="space-y-2 border-b py-3 last:border-0" data-testid="app-row">
      <div className="flex flex-wrap items-center gap-3">
        <span className="font-medium">{app.name}</span>
        <ContextBadges ids={app.contexts} contexts={contexts} />
        <span className="text-xs text-muted-foreground">connected {when(app.created_at)} · last used {when(app.last_used)}</span>
        <span className="ml-auto flex gap-1">
          <Button size="sm" variant="outline" onClick={() => { setPicked(app.contexts); setEditing(!editing) }}
            data-testid="app-change">Change contexts</Button>
          <Button size="sm" variant="ghost" onClick={disconnect} data-testid="app-revoke" title="Disconnect">
            <Trash2 className="h-4 w-4" />
          </Button>
        </span>
      </div>
      {editing && (
        <div className="space-y-2 rounded-md border p-3">
          <ContextPicker contexts={contexts} value={picked} onChange={setPicked} testid="app-contexts" />
          <div className="flex gap-2">
            <Button size="sm" onClick={save} data-testid="app-save">Save</Button>
            <Button size="sm" variant="ghost" onClick={() => setEditing(false)}>Cancel</Button>
          </div>
        </div>
      )}
      <ErrorAlert error={error} />
    </div>
  )
}

// ---------------------------------------------------------------- program keys
function NewKey({ contexts, onMade }) {
  const [name, setName] = useState('')
  const [picked, setPicked] = useState(() => defaults(contexts))
  const [days, setDays] = useState(90)
  const [made, setMade] = useState(null)
  const [error, setError] = useState(null)
  const create = async () => {
    setError(null)
    try {
      const r = await api.keyCreate({ name, contexts: picked, days })
      setMade(r.key)
      onMade()
    } catch (e) { setError(e) }
  }
  if (made) {
    return (
      <div className="space-y-2 rounded-md border border-amber-400 p-3" data-testid="key-made">
        <p className="text-sm"><b>Copy this key now.</b> It is shown only once; the memory keeps only a fingerprint of it.</p>
        <div className="flex gap-2">
          <code className="flex-1 break-all rounded bg-secondary px-2 py-1 font-mono text-xs" data-testid="key-value">{made}</code>
          <Button size="sm" variant="outline" title="Copy"
            onClick={() => navigator.clipboard?.writeText(made).then(() => toast.success('Copied'))}>
            <Copy className="h-4 w-4" />
          </Button>
        </div>
        <Button size="sm" variant="ghost" onClick={() => { setMade(null); setName('') }}>Done</Button>
      </div>
    )
  }
  return (
    <div className="space-y-3 rounded-md border p-3" data-testid="key-form">
      <label className="block text-sm">Name
        <Input value={name} onChange={(e) => setName(e.target.value)} placeholder="e.g. nightly worker"
          className="mt-1" data-testid="key-name" />
      </label>
      <div className="text-sm">It may use these contexts
        <div className="mt-1"><ContextPicker contexts={contexts} value={picked} onChange={setPicked} testid="key-contexts" /></div>
      </div>
      <label className="block text-sm">Expires after
        <select value={days} onChange={(e) => setDays(Number(e.target.value))} data-testid="key-days"
          className="ml-2 h-8 rounded-md border bg-transparent px-2 text-sm">
          {DAYS.map(([d, l]) => <option key={d} value={d}>{l}</option>)}
        </select>
      </label>
      <Button size="sm" onClick={create} disabled={!name.trim()} data-testid="key-create">
        <KeyRound className="mr-1 h-4 w-4" />Create key
      </Button>
      <ErrorAlert error={error} />
    </div>
  )
}

function KeyRow({ k, contexts, onChanged }) {
  const revoke = async () => {
    if (!window.confirm(`Revoke the key "${k.name}"? Anything using it stops at once.`)) return
    try {
      onChanged(await api.keyRevoke(k.prefix))
      toast.success('Key revoked')
    } catch (e) { toast.error(e.message) }
  }
  return (
    <div className="flex flex-wrap items-center gap-3 border-b py-3 last:border-0" data-testid="key-row">
      <span className="font-medium">{k.name}</span>
      <code className="font-mono text-xs text-muted-foreground">{k.prefix}…</code>
      <ContextBadges ids={k.contexts} contexts={contexts} />
      <span className="text-xs text-muted-foreground">
        made {when(k.created_at)} · {k.expires_at ? `expires ${new Date(k.expires_at).toLocaleDateString()}` : 'never expires'}
        {' '}· last used {when(k.last_used)}
      </span>
      <Button size="sm" variant="ghost" className="ml-auto" onClick={revoke} title="Revoke" data-testid="key-revoke">
        <Trash2 className="h-4 w-4" />
      </Button>
    </div>
  )
}

// ---------------------------------------------------------------- invites (owners)
function Invites() {
  const [rows, setRows] = useState(null)
  const [email, setEmail] = useState('')
  const [role, setRole] = useState('member')
  const [error, setError] = useState(null)
  const load = useCallback(() => api.accounts().then((r) => setRows(r.accounts)).catch(setError), [])
  useEffect(() => { load() }, [load])
  const invite = async () => {
    setError(null)
    try {
      await api.invite(email, role)
      toast.success(`${email} can now sign in with Google`)
      setEmail('')
      load()
    } catch (e) { setError(e) }
  }
  const withdraw = async (a) => {
    if (!window.confirm(`Withdraw ${a.email}? They are signed out at once and their apps stop.`)) return
    try { await api.withdraw(a.email); load() } catch (e) { setError(e) }
  }
  return (
    <Section title="Invites" right={<span className="text-xs text-muted-foreground">who may sign in with Google</span>}>
      <div className="mb-3 flex flex-wrap items-end gap-2" data-testid="invite-form">
        <Input value={email} onChange={(e) => setEmail(e.target.value)} placeholder="name@example.com"
          className="w-72" data-testid="invite-email" />
        <select value={role} onChange={(e) => setRole(e.target.value)} data-testid="invite-role"
          className="h-9 rounded-md border bg-transparent px-2 text-sm">
          <option value="member">member</option>
          <option value="owner">owner</option>
        </select>
        <Button size="sm" onClick={invite} disabled={!email.includes('@')} data-testid="invite-send">
          <UserPlus className="mr-1 h-4 w-4" />Invite
        </Button>
      </div>
      <p className="mb-3 text-xs text-muted-foreground">No email is sent: tell the person yourself to sign in at this address.</p>
      <ErrorAlert error={error} />
      {!rows ? <Loading /> : rows.map((a) => (
        <div key={a.email} className="flex flex-wrap items-center gap-3 border-b py-2 text-sm last:border-0" data-testid="invite-row">
          <span className="font-medium">{a.email}</span>
          <Badge variant={a.state === 'joined' ? 'success' : a.state === 'withdrawn' ? 'outline' : 'warning'}>{a.state}</Badge>
          <span className="text-xs text-muted-foreground">memory {a.user_id} · {a.role}{a.operator ? ' · operator' : ''}
            {a.last_sign_in && ` · last sign-in ${when(a.last_sign_in)}`}</span>
          {a.state !== 'withdrawn' && (
            <Button size="sm" variant="ghost" className="ml-auto" onClick={() => withdraw(a)} data-testid="invite-withdraw">
              Withdraw
            </Button>
          )}
        </div>
      ))}
    </Section>
  )
}

export default function AccessPage() {
  const [data, setData] = useState(null)
  const [error, setError] = useState(null)
  const [adding, setAdding] = useState(false)
  const load = useCallback(() => api.accessMine().then(setData).catch(setError), [])
  useEffect(() => { load() }, [load])
  if (error) return <ErrorAlert error={error} />
  if (!data) return <Loading lines={6} />
  return (
    <div className="space-y-6" data-testid="access-page">
      <Section title="Connected AI apps">
        {data.apps.length === 0
          ? <Empty>No apps connected. {data.auth === 'google'
            ? 'Give an AI app (Claude Code, claude.ai…) this memory\'s address and it asks you to sign in here.'
            : 'Apps connect by signing in when the memory runs in Google sign-in mode.'}</Empty>
          : data.apps.map((a) => <AppRow key={a.id} app={a} contexts={data.contexts} onChanged={setData} />)}
      </Section>
      <Section title="Program keys" right={!adding && (
        <Button size="sm" variant="outline" onClick={() => setAdding(true)} data-testid="key-new">
          <Plus className="mr-1 h-4 w-4" />New key
        </Button>)}>
        <p className="mb-3 text-xs text-muted-foreground">For scripts and a worker: sent as <code>Authorization: Bearer …</code>, reaching only the ticked contexts.</p>
        {adding && <div className="mb-3"><NewKey contexts={data.contexts} onMade={load} /></div>}
        {data.keys.length === 0 ? <Empty>No program keys.</Empty>
          : data.keys.map((k) => <KeyRow key={k.prefix} k={k} contexts={data.contexts} onChanged={setData} />)}
      </Section>
      {data.can_manage_access && <Invites />}
    </div>
  )
}
