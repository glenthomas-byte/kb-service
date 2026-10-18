// Memory (plan 11.1): find an entry by name, nickname or meaning (`find`), or browse by type, recently changed first
// or by name (`list_nodes`). Address: #/memory, #/memory/<type>.
import { useEffect, useState } from 'react'
import { Search } from 'lucide-react'
import { useKb } from '@/store/kb'
import { api } from '@/lib/api'
import { day, nice } from '@/lib/format'
import { href, useRoute } from '@/lib/route'
import { cn } from '@/lib/utils'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Empty, ErrorAlert, Loading, Section } from '@/components/kb'

const HOW = { exact: 'name', alias: 'nickname', segment: 'last part of the name', prefix: 'starts the same',
  fuzzy: 'similar spelling', vector: 'similar meaning' }

function Results({ q }) {
  const [out, setOut] = useState(null)
  const [error, setError] = useState(null)
  useEffect(() => {
    let live = true
    setOut(null); setError(null)
    const t = setTimeout(() => api.find(q, { limit: 25 }).then((r) => live && setOut(r), (e) => live && setError(e)), 250)
    return () => { live = false; clearTimeout(t) }
  }, [q])
  if (error) return <ErrorAlert error={error} />
  if (!out) return <Loading lines={5} />
  if (!out.matches.length) return <Empty>Nothing matches “{q}”.</Empty>
  return (
    <ul className="divide-y divide-border/60" data-testid="find-results">
      {out.matches.map((m) => (
        <li key={m.id} className="py-2">
          <a href={href('entry', m.id)} className="text-info hover:underline">{m.name}</a>
          <Badge variant="outline" className="ml-2">{nice(m.type)}</Badge>
          <span className="ml-2 text-xs text-muted-foreground">matched by {HOW[m.method] || m.method}</span>
          <p className="mt-0.5 line-clamp-2 text-sm text-muted-foreground">{m.label}</p>
        </li>
      ))}
    </ul>
  )
}

function Browse({ type }) {
  const changed = useKb((s) => s.changed)
  const [sort, setSort] = useState('updated')
  const [pages, setPages] = useState(null)
  const [error, setError] = useState(null)
  useEffect(() => {
    let live = true
    setPages(null)
    api.listNodes({ type, sort, limit: 50 }).then((r) => live && setPages([r]), (e) => live && setError(e))
    return () => { live = false }
  }, [type, sort, changed])
  const more = async () => {
    const last = pages[pages.length - 1]
    setPages([...pages, await api.listNodes({ type, sort, limit: 50, cursor: last.next_cursor })])
  }
  if (error) return <ErrorAlert error={error} />
  if (!pages) return <Loading lines={10} />
  const first = pages[0]
  const rows = pages.flatMap((p) => p.nodes)
  const all = Object.values(first.by_type).reduce((a, b) => a + b, 0)
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap gap-1" data-testid="types">
        <a href={href('memory')} className={cn('rounded-md px-2 py-0.5 text-sm', !type ? 'bg-secondary' : 'text-muted-foreground hover:text-foreground')}>
          everything <span className="font-mono text-xs">{all}</span>
        </a>
        {Object.entries(first.by_type).map(([t, n]) => (
          <a key={t} href={href('memory', t)}
            className={cn('rounded-md px-2 py-0.5 text-sm', type === t ? 'bg-secondary' : 'text-muted-foreground hover:text-foreground')}>
            {nice(t)} <span className="font-mono text-xs">{n}</span>
          </a>
        ))}
      </div>
      <div className="flex items-center gap-2 text-xs text-muted-foreground">
        <span>{first.total} {type ? nice(type) : 'entries'}</span>
        <span className="ml-auto">sort:</span>
        {[['updated', 'recently changed'], ['name', 'name']].map(([k, label]) => (
          <button key={k} onClick={() => setSort(k)} className={cn(sort === k ? 'text-foreground' : 'hover:text-foreground')}>{label}</button>
        ))}
      </div>
      <ul className="divide-y divide-border/60" data-testid="node-list">
        {rows.map((n) => (
          <li key={n.id} className="flex flex-wrap items-baseline gap-x-2 py-2">
            <a href={href('entry', n.id)} className="break-all text-info hover:underline">{n.name}</a>
            {!type && <Badge variant="outline">{nice(n.type)}</Badge>}
            {n.claims > 0 && <Badge variant="warning" title="unconfirmed facts or details">{n.claims} unconfirmed</Badge>}
            <span className="ml-auto text-xs text-muted-foreground">{n.facts} facts · {day(n.updated_at)}</span>
            {n.summary && <p className="w-full line-clamp-1 text-sm text-muted-foreground">{n.summary}</p>}
          </li>
        ))}
        {!rows.length && <li><Empty>No entries yet.</Empty></li>}
      </ul>
      {pages[pages.length - 1].next_cursor && <Button variant="secondary" size="sm" onClick={more}>Show more</Button>}
    </div>
  )
}

export default function MemoryPage() {
  const { args } = useRoute()
  const [q, setQ] = useState('')
  return (
    <div className="mx-auto max-w-4xl space-y-4">
      <div className="relative">
        <Search className="absolute left-3 top-2.5 h-4 w-4 text-muted-foreground" />
        <Input className="pl-9" value={q} onChange={(e) => setQ(e.target.value)} autoFocus data-testid="memory-search"
          placeholder="Find by name, nickname or meaning — e.g. Dev, the dentist, revenue cube" />
      </div>
      <Section title={q.trim() ? `Matches for “${q.trim()}”` : 'Browse'}>
        {q.trim() ? <Results q={q.trim()} /> : <Browse type={args[0]} />}
      </Section>
    </div>
  )
}
