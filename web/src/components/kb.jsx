// Shared building blocks for the kb-proto pages.
import { createContext, useContext, useState } from 'react'
import { api } from '@/lib/api'

export const Nav = createContext({ openEntity: () => {}, openSource: () => {} })
export const useNav = () => useContext(Nav)

export function Button({ variant = 'default', className = '', ...props }) {
  const styles = {
    primary: 'bg-fuchsia-600 text-white hover:bg-fuchsia-500',
    good:    'bg-emerald-700 text-white hover:bg-emerald-600',
    danger:  'border border-red-900 text-red-300 hover:bg-red-950/50',
    default: 'border border-neutral-700 text-neutral-300 hover:bg-neutral-900',
  }
  return (
    <button {...props}
      className={`rounded-md px-3 py-1.5 text-sm font-medium transition disabled:opacity-40 ${styles[variant]} ${className}`} />
  )
}

export function Input(props) {
  return (
    <input {...props}
      className={`rounded-md border border-neutral-800 bg-neutral-900 px-3 py-2 text-sm outline-none
                  focus:border-fuchsia-600 ${props.className || ''}`} />
  )
}

export function ErrorBox({ error }) {
  if (!error) return null
  return (
    <pre className="whitespace-pre-wrap rounded-lg border border-red-900 bg-red-950/40 p-4 text-xs text-red-300">
      {error}
    </pre>
  )
}

export function Panel({ title, children, right, className = '' }) {
  return (
    <section className={`rounded-lg border border-neutral-800 bg-neutral-900/40 ${className}`}>
      {title && (
        <div className="flex items-center gap-3 border-b border-neutral-800 px-4 py-2">
          <h3 className="text-xs font-semibold uppercase tracking-wide text-neutral-400">{title}</h3>
          <div className="ml-auto">{right}</div>
        </div>
      )}
      <div className="p-4">{children}</div>
    </section>
  )
}

const FLAG_STYLE = {
  merge_candidate: 'border-amber-700 text-amber-300',
  retraction: 'border-red-800 text-red-300',
  invalidation: 'border-orange-800 text-orange-300',
  very_low_confidence: 'border-red-800 text-red-300',
  low_confidence: 'border-yellow-800 text-yellow-300',
}

export function Badge({ children, tone }) {
  return (
    <span className={`inline-block rounded border px-1.5 py-0.5 font-mono text-[11px]
                      ${tone || 'border-neutral-700 text-neutral-400'}`}>{children}</span>
  )
}

export function Flags({ flags }) {
  return <span className="flex flex-wrap gap-1">{flags.map((f) => <Badge key={f} tone={FLAG_STYLE[f]}>{f}</Badge>)}</span>
}

export function SourceLink({ id }) {
  const { openSource } = useNav()
  return (
    <button onClick={() => openSource(id)} className="font-mono text-xs text-cyan-400 hover:underline">{id}</button>
  )
}

export function EntityLink({ id, name }) {
  const { openEntity } = useNav()
  if (!id) return <span>{name}</span>
  return <button onClick={() => openEntity(id)} className="text-cyan-300 hover:underline">{name}</button>
}

export function Attrs({ attrs }) {
  const items = Object.entries(attrs || {})
  if (!items.length) return null
  return (
    <span className="text-xs text-neutral-400">
      {items.map(([k, v]) => <span key={k} className="mr-2"><span className="text-neutral-500">{k}=</span>{String(v)}</span>)}
    </span>
  )
}

// One modal for viewing an original message (cited source).
export function SourceModal({ id, onClose }) {
  const [src, setSrc] = useState(null)
  const [error, setError] = useState(null)
  const [loaded, setLoaded] = useState(null)
  if (id && loaded !== id) {
    setLoaded(id); setSrc(null); setError(null)
    api.source(id).then(setSrc).catch((e) => setError(e.message))
  }
  if (!id) return null
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4" onClick={onClose}>
      <div className="max-h-[85vh] w-full max-w-3xl overflow-auto rounded-lg border border-neutral-700 bg-neutral-950 p-5"
           onClick={(e) => e.stopPropagation()}>
        <div className="mb-3 flex items-center gap-3">
          <span className="font-mono text-sm text-cyan-400">{id}</span>
          {src && <span className="text-xs text-neutral-500">
            {src.title} · {src.domain_truth} · {src.channel} · received {src.received_at?.slice(0, 10)} · {src.tier}
          </span>}
          <Button className="ml-auto" onClick={onClose}>Close</Button>
        </div>
        <ErrorBox error={error} />
        {src ? <pre className="whitespace-pre-wrap font-sans text-sm text-neutral-200">{src.text}</pre>
             : !error && <p className="text-sm text-neutral-500">Loading…</p>}
      </div>
    </div>
  )
}

// Full proposal with optional review controls. `onDecided(updated)` after accept/edit/reject.
export function ProposalView({ proposal: p, onDecided, readOnly = false }) {
  const [dropLinks, setDropLinks] = useState([])
  const [dropEntities, setDropEntities] = useState([])
  const [dropInval, setDropInval] = useState([])
  const [note, setNote] = useState('')
  const [busy, setBusy] = useState(null)
  const [error, setError] = useState(null)
  const [shownId, setShownId] = useState(p.id)
  if (shownId !== p.id) {  // a different proposal was selected: clear the selections
    setShownId(p.id); setDropLinks([]); setDropEntities([]); setDropInval([]); setNote(''); setError(null)
  }

  const toggle = (list, set, v) => set(list.includes(v) ? list.filter((x) => x !== v) : [...list, v])
  const removals = dropLinks.length + dropEntities.length + dropInval.length

  async function act(kind) {
    setBusy(kind); setError(null)
    try {
      let out
      if (kind === 'accept') out = await api.accept(p.id, note || null)
      if (kind === 'edit') out = await api.edit(p.id, {
        drop_links: dropLinks, drop_entities: dropEntities, drop_invalidations: dropInval, note: note || null })
      if (kind === 'reject') out = await api.reject(p.id, note || null)
      onDecided?.(out)
    } catch (e) { setError(e.message) } finally { setBusy(null) }
  }

  const canEdit = !readOnly
  const Check = ({ checked, onChange }) => canEdit
    ? <input type="checkbox" checked={checked} onChange={onChange} title="Remove this item"
             className="mt-1 accent-red-500" />
    : null

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-mono text-sm text-neutral-300">{p.id}</span>
        <Badge tone={p.decision ? 'border-emerald-800 text-emerald-300' : undefined}>
          {p.decision ? `decided: ${p.decision}` : `status: ${p.status}`}
        </Badge>
        {p.needs_review_b && <Badge tone="border-fuchsia-700 text-fuchsia-300">needs review (option B)</Badge>}
        {p.would_auto_confirm && <Badge tone="border-emerald-800 text-emerald-300">would auto-confirm</Badge>}
        <Flags flags={p.flags} />
      </div>

      <Panel title="Original message" right={<SourceLink id={p.source.id} />}>
        <div className="mb-2 text-xs text-neutral-500">
          {p.source.title ? `${p.source.title} · ` : ''}{p.source.domain} · {p.source.channel} · received {p.source.received_at.slice(0, 10)}
        </div>
        <pre className="max-h-64 overflow-auto whitespace-pre-wrap font-sans text-sm text-neutral-200">{p.source.text}</pre>
      </Panel>

      {p.no_facts_reason && <p className="text-sm text-neutral-400">No facts: {p.no_facts_reason}</p>}

      {p.entities.length > 0 && (
        <Panel title={`Things (${p.entities.length})`}>
          <ul className="space-y-2">
            {p.entities.map((e) => (
              <li key={e.ref} className="flex gap-2 text-sm">
                {e.decision !== 'match'
                  ? <Check checked={dropEntities.includes(e.ref)} onChange={() => toggle(dropEntities, setDropEntities, e.ref)} />
                  : canEdit && <span className="w-[13px]" />}
                <div className={dropEntities.includes(e.ref) ? 'line-through opacity-50' : ''}>
                  <EntityLink id={e.existing_id} name={e.name} />{' '}
                  <span className="text-xs text-neutral-500">{e.type}</span>{' '}
                  <Badge tone={e.decision === 'match' ? undefined : 'border-sky-800 text-sky-300'}>
                    {e.decision === 'match' ? 'existing' : e.decision}
                  </Badge>{' '}
                  <Attrs attrs={e.attributes} />
                  {e.possible_same_as?.length > 0 && (
                    <div className="text-xs text-amber-300">
                      possibly the same as {e.possible_same_as.map((x) => x.name).join(', ')} — {e.same_as_reason}
                    </div>
                  )}
                </div>
              </li>
            ))}
          </ul>
        </Panel>
      )}

      {p.links.length > 0 && (
        <Panel title={`Facts (${p.links.length})`}>
          <ul className="space-y-3">
            {p.links.map((l) => (
              <li key={l.index} className="flex gap-2 text-sm">
                <Check checked={dropLinks.includes(l.index)} onChange={() => toggle(dropLinks, setDropLinks, l.index)} />
                <div className={dropLinks.includes(l.index) ? 'line-through opacity-50' : ''}>
                  <div className="font-mono text-[13px] text-neutral-100">{l.fact}</div>
                  <div className="flex flex-wrap gap-3 text-xs text-neutral-500">
                    <span>{l.valid_from || '?'} → {l.valid_to || 'present'}</span>
                    <span>confidence {l.confidence}</span>
                    <Attrs attrs={l.attributes} />
                  </div>
                  {l.evidence && <div className="mt-0.5 text-xs italic text-neutral-400">“{l.evidence}”</div>}
                </div>
              </li>
            ))}
          </ul>
        </Panel>
      )}

      {p.invalidations.length > 0 && (
        <Panel title={`Changes to existing facts (${p.invalidations.length})`}>
          <ul className="space-y-3">
            {p.invalidations.map((x) => (
              <li key={x.index} className="flex gap-2 text-sm">
                <Check checked={dropInval.includes(x.index)} onChange={() => toggle(dropInval, setDropInval, x.index)} />
                <div className={dropInval.includes(x.index) ? 'line-through opacity-50' : ''}>
                  <Badge tone={x.action === 'retract' ? 'border-red-800 text-red-300' : 'border-orange-800 text-orange-300'}>
                    {x.action === 'retract' ? 'never true' : `ended ${x.at || ''}`}
                  </Badge>{' '}
                  <span className="font-mono text-[12px] text-neutral-300">{x.link}</span>
                  <div className="text-xs text-neutral-400">{x.reason}</div>
                </div>
              </li>
            ))}
          </ul>
        </Panel>
      )}

      {p.events.length > 0 && (
        <Panel title={`Encounters (${p.events.length})`}>
          <ul className="space-y-1 text-sm text-neutral-300">
            {p.events.map((ev, i) => (
              <li key={i}>{ev.occurred_on}: {ev.people.join(", ")}{ev.context_name && <span className="text-neutral-500"> @ {ev.context_name}</span>}</li>
            ))}
          </ul>
        </Panel>
      )}

      {(p.dropped?.length > 0 || p.warnings?.length > 0) && (
        <details className="text-xs text-neutral-500">
          <summary className="cursor-pointer">Removed automatically / warnings ({(p.dropped?.length || 0) + (p.warnings?.length || 0)})</summary>
          <ul className="mt-2 space-y-1 font-mono">
            {[...(p.dropped || []), ...(p.warnings || [])].map((d, i) =>
              <li key={i}>{typeof d === "string" ? d : `${d.entity || d.type || ""} — ${d.why || JSON.stringify(d)}`}</li>)}
          </ul>
        </details>
      )}

      {canEdit && (
        <div className="space-y-2 rounded-lg border border-neutral-800 p-4">
          <p className="text-xs text-neutral-500">
            Tick items above to remove them, then <b>Accept with removals</b>. Reject undoes everything this message added.
          </p>
          <Input value={note} onChange={(e) => setNote(e.target.value)} placeholder="Note (optional)" className="w-full" />
          <div className="flex flex-wrap gap-2">
            <Button variant="good" onClick={() => act('accept')} disabled={!!busy || removals > 0}>
              {busy === 'accept' ? 'Accepting…' : 'Accept'}
            </Button>
            <Button variant="primary" onClick={() => act('edit')} disabled={!!busy || removals === 0}>
              {busy === 'edit' ? 'Saving…' : removals ? `Accept with ${removals} removal${removals === 1 ? '' : 's'}` : 'Accept with removals'}
            </Button>
            <Button variant="danger" onClick={() => act('reject')} disabled={!!busy}>
              {busy === 'reject' ? 'Rejecting…' : 'Reject'}
            </Button>
          </div>
          <ErrorBox error={error} />
        </div>
      )}
    </div>
  )
}
