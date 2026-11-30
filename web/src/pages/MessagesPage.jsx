// Messages (plan 11.1): search the original messages by words and meaning (`search_messages`), write a note
// (`capture`), and what is waiting at each stage (`ingest_status`). Address: #/messages.
import { useEffect, useState } from 'react'
import { Search } from 'lucide-react'
import { toast } from 'sonner'
import { useKb } from '@/store/kb'
import { api } from '@/lib/api'
import { day } from '@/lib/format'
import { href } from '@/lib/route'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Textarea } from '@/components/ui/textarea'
import { Empty, ErrorAlert, Loading, Section, Snippet } from '@/components/kb'

const HOW = { words: 'words', meaning: 'meaning', entity: 'involves', recent: 'recent' }

function Results({ query, entity }) {
  const [out, setOut] = useState(null)
  const [error, setError] = useState(null)
  useEffect(() => {
    let live = true
    setOut(null); setError(null)
    const t = setTimeout(() => api.searchMessages({ query: query || null, entity: entity || null, limit: 30 })
      .then((r) => live && setOut(r), (e) => live && setError(e)), 300)
    return () => { live = false; clearTimeout(t) }
  }, [query, entity])
  if (error) return <ErrorAlert error={error} />
  if (!out) return <Loading lines={6} />
  return (
    <div className="space-y-2">
      {out.notes?.map((n, i) => <p key={i} className="text-xs text-muted-foreground">{n}</p>)}
      <ul className="divide-y divide-border/60" data-testid="message-results">
        {out.results.map((m) => (
          <li key={m.chunk_id} className="py-2">
            <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
              <a href={href('message', m.source_id)} className="text-info hover:underline">{m.channel} · {day(m.received_at)}</a>
              {m.domain && <Badge variant="outline">{m.domain}</Badge>}
              <span className="ml-auto">matched by {m.how_matched.map((h) => HOW[h] || h).join(' + ')}</span>
            </div>
            <p className="mt-0.5 text-sm text-muted-foreground"><Snippet html={m.snippet} /></p>
          </li>
        ))}
        {!out.results.length && <li><Empty>No messages match.</Empty></li>}
      </ul>
    </div>
  )
}

function Note() {
  const loadOverview = useKb((s) => s.loadOverview)
  const [text, setText] = useState('')
  const [contexts, setContexts] = useState([])
  const [context, setContext] = useState('')
  useEffect(() => {
    api.contexts().then((c) => {
      const live = c.contexts.filter((x) => !x.archived)
      setContexts(live)
      if (live.length === 1) setContext(live[0].id)
    }, () => null)
  }, [])
  const [busy, setBusy] = useState(false)
  const save = async (e) => {
    e.preventDefault()
    setBusy(true)
    try {
      const r = await api.capture({ text: text.trim(), context: context || null })
      // the reply hands its sorting task to whoever typed the note; the web cannot do it, so give it back now
      await Promise.all((r.tasks || []).map((t) => api.releaseTask(t.id).catch(() => null)))
      toast.success(r.duplicate ? 'Already stored (the same note)' : 'Stored',
        { description: r.duplicate ? undefined : 'Your AI sorts it and finds its facts the next time it takes its tasks.' })
      setText('')
      loadOverview()
    } catch (err) {
      toast.error(err.message, { description: err.hint })
    } finally {
      setBusy(false)
    }
  }
  return (
    <form onSubmit={save} className="space-y-2">
      <Textarea rows={3} value={text} onChange={(e) => setText(e.target.value)} data-testid="note"
        placeholder="Write something to remember — e.g. Lunch with Priya; she starts at Globex in November." />
      <div className="flex flex-wrap items-center gap-2">
        {contexts.length > 1 && (
          <select value={context} onChange={(e) => setContext(e.target.value)} data-testid="note-context"
            title="Which part of your life it belongs to" className="h-8 rounded-md border bg-transparent px-2 text-sm">
            <option value="" disabled>which context?</option>
            {contexts.filter((c) => !c.parent).flatMap((w) => [w, ...contexts.filter((c) => c.parent === w.id)]).map((c) => (
              <option key={c.id} value={c.id}>{c.parent ? '\u00a0\u00a0↳ ' : ''}{c.name}{c.private ? ' (private)' : ''}</option>))}
          </select>
        )}
        <Button type="submit" size="sm" disabled={!text.trim() || busy || (contexts.length > 1 && !context)}
          data-testid="note-save">Store it</Button>
      </div>
    </form>
  )
}

function Waiting() {
  const changed = useKb((s) => s.changed)
  const [s, setS] = useState(null)
  useEffect(() => { api.ingestStatus().then(setS, () => null) }, [changed])
  if (!s) return <Loading lines={3} />
  const tasks = [['sorting', s.triage_tasks], ['finding facts', s.extract_tasks], ['duplicate checks', s.dedupe_tasks]]
  const fmt = (by) => Object.entries(by || {}).map(([st, n]) => `${n} ${st}`).join(', ') || 'none'
  return (
    <dl className="space-y-1 text-sm">
      <div className="flex justify-between gap-2"><dt className="text-muted-foreground">messages</dt>
        <dd data-testid="tiers">{Object.entries(s.tiers).map(([t, n]) => `${n} ${t === 'inbox' ? 'new' : t === 'staged' ? 'sorted, facts not taken yet' : 'done'}`).join(' · ')}</dd></div>
      {tasks.map(([label, by]) => (
        <div key={label} className="flex justify-between gap-2"><dt className="text-muted-foreground">{label} for your AI</dt><dd>{fmt(by)}</dd></div>
      ))}
      {s.oldest_inbox_minutes != null && <p className="text-xs text-muted-foreground">Oldest new message: {Math.round(s.oldest_inbox_minutes)} min</p>}
      {s.last_sweep && <p className="text-xs text-muted-foreground">Last sweep {new Date(s.last_sweep).toLocaleString()}</p>}
    </dl>
  )
}

export default function MessagesPage() {
  const [query, setQuery] = useState('')
  const [entity, setEntity] = useState('')
  const searching = query.trim() || entity.trim()
  return (
    <div className="mx-auto grid max-w-6xl grid-cols-1 gap-4 lg:grid-cols-[1fr_320px] [&>*]:min-w-0">
      <div className="space-y-3">
        <div className="flex flex-wrap gap-2">
          <div className="relative min-w-60 flex-1">
            <Search className="absolute left-3 top-2.5 h-4 w-4 text-muted-foreground" />
            <Input className="pl-9" value={query} onChange={(e) => setQuery(e.target.value)} autoFocus data-testid="message-search"
              placeholder="Search messages by words or meaning" />
          </div>
          <Input className="w-48" value={entity} onChange={(e) => setEntity(e.target.value)} placeholder="involving (name)" />
        </div>
        <Section title={searching ? 'Messages' : 'Search'}>
          {searching ? <Results query={query.trim()} entity={entity.trim()} />
            : <Empty>Type words or a name. Matches by words and by meaning are combined; open a message to see what was taken from it.</Empty>}
        </Section>
      </div>
      <div className="space-y-4">
        <Section title="Write a note"><Note /></Section>
        <Section title="Coming in"><Waiting /></Section>
      </div>
    </div>
  )
}

