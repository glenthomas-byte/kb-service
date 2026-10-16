import { Fragment, useEffect, useState } from 'react'
import { api } from '@/lib/api'
import { Attrs, Badge, EntityLink, ErrorBox, Input, Panel, SourceLink, useNav } from '@/components/kb'

const TYPES = ['', 'person', 'organization', 'place', 'event', 'group', 'document', 'table', 'column',
               'metric', 'business_rule', 'process', 'step', 'unclassified']

function linkState(l) {
  if (l.status === 'retracted') return <Badge tone="border-red-800 text-red-300">never true</Badge>
  if (l.valid_to) return <Badge tone="border-neutral-700 text-neutral-500">ended</Badge>
  return null
}

function EntityDetail({ id }) {
  const [d, setD] = useState(null)
  const [error, setError] = useState(null)
  useEffect(() => {
    setD(null); setError(null)
    api.entity(id).then(setD).catch((e) => setError(e.message))
  }, [id])
  if (error) return <ErrorBox error={error} />
  if (!d) return <p className="text-sm text-neutral-500">Loading…</p>
  const e = d.entity
  return (
    <div className="space-y-4">
      <div>
        <h3 className="text-xl font-semibold">{e.name}</h3>
        <div className="text-xs text-neutral-500">
          {e.type} · {e.id}{e.aliases.length ? ` · aka ${e.aliases.join(', ')}` : ''}
        </div>
      </div>
      {Object.keys(e.attributes).length > 0 && (
        <Panel title="Attributes">
          <dl className="grid grid-cols-[max-content_1fr] gap-x-4 gap-y-1 text-sm">
            {Object.entries(e.attributes).map(([k, v]) => (
              <Fragment key={k}><dt className="text-neutral-500">{k}</dt><dd className="text-neutral-200">{String(v)}</dd></Fragment>
            ))}
          </dl>
        </Panel>
      )}
      <Panel title={`Facts (${d.links.length})`}>
        {!d.links.length && <p className="text-sm text-neutral-500">None.</p>}
        <ul className="space-y-2">
          {d.links.map((l) => (
            <li key={l.id} className={`text-sm ${l.status === 'retracted' || l.valid_to ? 'opacity-60' : ''}`}>
              <div className="flex flex-wrap items-center gap-2">
                {l.direction === 'out'
                  ? <><span className="text-neutral-400">{e.name}</span> <span className="font-mono text-fuchsia-300">{l.type}</span> → <EntityLink id={l.other.id} name={l.other.name} /></>
                  : <><EntityLink id={l.other.id} name={l.other.name} /> <span className="font-mono text-fuchsia-300">{l.type}</span> → <span className="text-neutral-400">{e.name}</span></>}
                {linkState(l)}
              </div>
              <div className="flex flex-wrap gap-3 text-xs text-neutral-500">
                <span>{l.valid_from || '?'} → {l.valid_to || 'present'}</span>
                <Attrs attrs={l.attributes} />
                <SourceLink id={l.source_id} />
              </div>
            </li>
          ))}
        </ul>
      </Panel>
      {d.encounters.length > 0 && (
        <Panel title={`Encounters (${d.encounters.length})`}>
          <ul className="space-y-1 text-sm text-neutral-300">
            {d.encounters.map((ev) => (
              <li key={ev.id}>{ev.occurred_on}: {ev.people.join(', ')}
                {ev.context_name && <span className="text-neutral-500"> @ {ev.context_name}</span>} <SourceLink id={ev.source_id} /></li>
            ))}
          </ul>
        </Panel>
      )}
      {d.suspected_duplicates.length > 0 && (
        <p className="text-sm text-amber-300">Possible duplicate — see the Duplicates tab.</p>
      )}
    </div>
  )
}

export default function BrowsePage({ entityId }) {
  const { openEntity } = useNav()
  const [q, setQ] = useState('')
  const [type, setType] = useState('')
  const [list, setList] = useState(null)
  const [error, setError] = useState(null)

  useEffect(() => {
    const t = setTimeout(() => api.entities({ q, type, limit: 300 }).then(setList).catch((e) => setError(e.message)), 200)
    return () => clearTimeout(t)
  }, [q, type])

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-2">
        <h2 className="mr-2 text-lg font-semibold">Browse</h2>
        <Input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Filter by name or alias" className="w-64" />
        <select value={type} onChange={(e) => setType(e.target.value)}
          className="rounded-md border border-neutral-800 bg-neutral-900 px-2 py-2 text-sm">
          {TYPES.map((t) => <option key={t} value={t}>{t || 'all types'}</option>)}
        </select>
        {list && <span className="text-xs text-neutral-500">{list.total} things</span>}
      </div>
      <ErrorBox error={error} />
      <div className="grid gap-4 lg:grid-cols-[340px_1fr]">
        <ul className="max-h-[75vh] space-y-0.5 overflow-auto pr-1">
          {list?.items.map((e) => (
            <li key={e.id}>
              <button onClick={() => openEntity(e.id)}
                className={`flex w-full items-center gap-2 rounded px-2 py-1.5 text-left text-sm transition ${
                  entityId === e.id ? 'bg-neutral-800' : 'hover:bg-neutral-900'}`}>
                <span className="truncate text-neutral-200">{e.name}</span>
                <span className="ml-auto shrink-0 text-xs text-neutral-500">{e.type} · {e.links}</span>
              </button>
            </li>
          ))}
        </ul>
        <div>{entityId ? <EntityDetail id={entityId} /> : <p className="text-sm text-neutral-500">Pick something on the left.</p>}</div>
      </div>
    </div>
  )
}
