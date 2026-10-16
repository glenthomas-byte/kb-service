import { useEffect, useState } from 'react'
import { api } from '@/lib/api'
import { Button, EntityLink, ErrorBox, Panel } from '@/components/kb'

function Side({ e }) {
  return (
    <div className="flex-1 rounded-md border border-neutral-800 p-3">
      <div className="text-sm"><EntityLink id={e.id} name={e.name} /> <span className="text-xs text-neutral-500">{e.type}</span></div>
      <div className="text-xs text-neutral-500">{e.id} · {e.links} facts{e.aliases.length ? ` · aka ${e.aliases.join(', ')}` : ''}</div>
    </div>
  )
}

export default function DuplicatesPage({ onChanged }) {
  const [rows, setRows] = useState(null)
  const [busy, setBusy] = useState(null)
  const [error, setError] = useState(null)
  const [done, setDone] = useState([])

  const load = () => api.duplicates().then(setRows).catch((e) => setError(e.message))
  useEffect(() => { load() }, [])

  async function run(id, fn, label) {
    setBusy(id); setError(null)
    try { await fn(); setDone((d) => [label, ...d]); load(); onChanged?.() }
    catch (e) { setError(e.message) } finally { setBusy(null) }
  }

  return (
    <div className="space-y-4">
      <h2 className="text-lg font-semibold">Possible duplicates</h2>
      <p className="text-sm text-neutral-400">
        Things the system thinks may be the same (e.g. a nickname and a full name). It never merges these on its own.
      </p>
      <ErrorBox error={error} />
      {rows && !rows.length && <p className="text-sm text-neutral-500">No suspected duplicates.</p>}
      {rows?.map((x) => (
        <Panel key={x.id} title={x.reason}>
          <div className="flex flex-col gap-3 md:flex-row">
            <Side e={x.a} /><Side e={x.b} />
          </div>
          <div className="mt-3 flex flex-wrap gap-2">
            <Button variant="good" disabled={!!busy}
              onClick={() => run(x.id, () => api.merge(x.a.id, x.b.id, 'same (web)'), `Merged ${x.b.name} into ${x.a.name}`)}>
              Same — keep “{x.a.name}”
            </Button>
            <Button variant="good" disabled={!!busy}
              onClick={() => run(x.id, () => api.merge(x.b.id, x.a.id, 'same (web)'), `Merged ${x.a.name} into ${x.b.name}`)}>
              Same — keep “{x.b.name}”
            </Button>
            <Button disabled={!!busy}
              onClick={() => run(x.id, () => api.notDuplicate(x.id, 'different (web)'), `${x.a.name} ≠ ${x.b.name}`)}>
              Different
            </Button>
          </div>
        </Panel>
      ))}
      {done.length > 0 && <ul className="text-xs text-emerald-400">{done.map((d, i) => <li key={i}>✓ {d}</li>)}</ul>}
    </div>
  )
}
