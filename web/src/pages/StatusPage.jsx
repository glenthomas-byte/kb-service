// Status (plan 11.1): what this memory holds, what waits for the owner and their AI, background jobs, backups,
// connectors (run one now) and the vocabulary (types of entries, relations, synonyms).
import { useEffect, useState } from 'react'
import { toast } from 'sonner'
import { useKb } from '@/store/kb'
import { api } from '@/lib/api'
import { nice } from '@/lib/format'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Badge } from '@/components/ui/badge'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table'
import { Empty, ErrorAlert, Loading, Section } from '@/components/kb'

const when = (iso) => (iso ? new Date(iso).toLocaleString() : 'never')

function Counts({ items }) {
  return (
    <dl className="grid grid-cols-2 gap-x-4 gap-y-1 text-sm sm:grid-cols-3">
      {items.map(([k, v]) => (
        <div key={k} className="flex justify-between gap-2 border-b border-border/50 py-1">
          <dt className="text-muted-foreground">{k.replaceAll('_', ' ')}</dt>
          <dd className="font-mono" data-testid={`count-${k}`}>{v}</dd>
        </div>
      ))}
    </dl>
  )
}

function Connectors({ c, onRan }) {
  const [busy, setBusy] = useState(null)
  const [name, setName] = useState(c.available[0] || '')
  const [scope, setScope] = useState('')
  const run = async (n, sc) => {
    setBusy(`${n}:${sc}`)
    try {
      const r = await api.runConnector(n, sc)
      if (r.error) toast.error(`${n} ${sc}: ${r.error}`)
      else toast.success(`${n} ${sc}: ${r.stored} stored, ${r.duplicates} already there`,
        { description: r.stored ? 'Your AI sorts them the next time it takes its tasks.' : undefined })
      onRan()
    } catch (e) {
      toast.error(e.message, { description: e.hint })
    } finally {
      setBusy(null)
    }
  }
  const configured = Object.entries(c.configured)
  return (
    <div className="space-y-3 text-sm">
      {configured.length ? (
        <ul className="divide-y divide-border/60">
          {configured.flatMap(([n, conf]) => (conf.scopes || []).map((sc) => (
            <li key={`${n}:${sc}`} className="flex flex-wrap items-center gap-2 py-1.5">
              <span className="font-medium">{n}</span><span className="text-muted-foreground">{sc}</span>
              <span className="text-xs text-muted-foreground">every {conf.every_minutes || 60} min</span>
              <Button size="sm" variant="secondary" className="ml-auto h-7" disabled={!!busy} onClick={() => run(n, sc)}>Run now</Button>
            </li>
          )))}
        </ul>
      ) : <Empty>No connectors set to run on their own.</Empty>}
      {Object.entries(c.last_runs).map(([n, r]) => (
        <p key={n} className="text-xs text-muted-foreground">Last {n} run {when(r.at)} — <span className={r.outcome === 'ok' ? '' : 'text-destructive'}>{r.detail}</span></p>
      ))}
      <form className="flex flex-wrap items-center gap-2" onSubmit={(e) => { e.preventDefault(); run(name, scope.trim()) }}>
        <span className="text-muted-foreground">Pull once from</span>
        <select className="h-8 rounded-md border bg-transparent px-2" value={name} onChange={(e) => setName(e.target.value)}>
          {c.available.map((n) => <option key={n} value={n}>{n}</option>)}
        </select>
        <Input className="h-8 w-56" value={scope} onChange={(e) => setScope(e.target.value)} placeholder="what (for file: a file name)" />
        <Button size="sm" type="submit" className="h-8" disabled={!!busy || !scope.trim() || !name}>Pull</Button>
      </form>
      <p className="text-xs text-muted-foreground">Slack, email and others come through your AI&apos;s own tools (ingest_slack, ingest_batch).</p>
    </div>
  )
}

function Vocabulary() {
  const [s, setS] = useState(null)
  useEffect(() => { api.schema().then(setS, () => setS(false)) }, [])
  if (s === null) return <Loading lines={4} />
  if (!s) return <Empty>Could not load the vocabulary.</Empty>
  const types = Object.entries(s.entity_types).filter(([, t]) => !t.reserved)
  const rels = Object.entries(s.link_types)
  const syn = Object.entries(s.synonyms).flatMap(([kind, m]) => Object.entries(m).map(([a, b]) => [kind, a, b]))
  const origin = (o) => o && o !== 'base' && <Badge variant="info" className="ml-1">{o === 'user' ? 'yours' : o}</Badge>
  return (
    <div className="grid grid-cols-1 gap-4 text-sm lg:grid-cols-3 [&>*]:min-w-0">
      <div>
        <h4 className="mb-1 text-xs uppercase tracking-wide text-muted-foreground">Kinds of entries ({types.length})</h4>
        <ul className="space-y-1">{types.map(([k, t]) => (
          <li key={k}>{nice(k)}{origin(t.origin)}
            {Object.keys(t.attributes || {}).length > 0 && <span className="block text-xs text-muted-foreground">{Object.keys(t.attributes).map(nice).join(', ')}</span>}</li>
        ))}</ul>
      </div>
      <div>
        <h4 className="mb-1 text-xs uppercase tracking-wide text-muted-foreground">Relations ({rels.length})</h4>
        <ul className="space-y-1">{rels.map(([k, r]) => (
          <li key={k}>{nice(k)}{origin(r.origin)}
            <span className="block text-xs text-muted-foreground">{r.from.map(nice).join(' / ')} → {r.to.map(nice).join(' / ')}</span></li>
        ))}</ul>
      </div>
      <div>
        <h4 className="mb-1 text-xs uppercase tracking-wide text-muted-foreground">Other words for them ({syn.length})</h4>
        <ul className="space-y-0.5 text-xs">{syn.map(([kind, a, b]) => (
          <li key={`${kind}-${a}`}><span className="text-muted-foreground">{nice(a)}</span> → {nice(b)}</li>
        ))}</ul>
      </div>
    </div>
  )
}

export default function StatusPage() {
  const { overview: o, overviewError, loadOverview } = useKb()
  if (overviewError) return <ErrorAlert error={overviewError} />
  if (!o) return <Loading lines={8} />
  const entries = Object.values(o.entries).reduce((a, b) => a + b, 0)
  const tasks = Object.entries(o.ai_tasks).flatMap(([kind, by]) => Object.entries(by).map(([st, n]) => [`${kind} ${st}`, n]))
  return (
    <div className="grid grid-cols-1 gap-4 lg:grid-cols-2 [&>*]:min-w-0">
      {o.encryption_warning && (
        <div role="alert" data-testid="encryption-warning"
             className="rounded-md border border-warning/50 bg-warning/10 p-3 text-sm lg:col-span-2">
          Not encrypted: {o.encryption_warning}
        </div>
      )}
      <Section title="Memory">
        <Counts items={[['entries', entries], ['facts', o.facts], ['events', o.events],
          ...Object.entries(o.messages).map(([tier, n]) => [`messages ${tier}`, n])]} />
        <p className="mt-3 text-xs text-muted-foreground">Schema {o.schema_version}</p>
      </Section>
      <Section title="Entries by type">
        <Counts items={Object.entries(o.entries)} />
      </Section>
      <Section title="Waiting for you">
        <Counts items={[['items', o.waiting.total], ['unconfirmed claims', o.unconfirmed_claims],
          ...Object.entries(o.waiting).filter(([k]) => k !== 'total')]} />
      </Section>
      <Section title="Waiting for your AI">
        {tasks.length ? <Counts items={tasks} /> : <Empty>No AI tasks waiting.</Empty>}
        <p className="mt-3 text-xs text-muted-foreground">Your AI picks these up through its memory tools (next_tasks).</p>
      </Section>
      <Section title="Background jobs" className="lg:col-span-2">
        <div className="overflow-x-auto">
          <Table>
            <TableHeader>
              <TableRow><TableHead>Job</TableHead><TableHead>Every</TableHead><TableHead>Last run</TableHead><TableHead>Outcome</TableHead></TableRow>
            </TableHeader>
            <TableBody>
              {Object.entries(o.jobs).map(([name, j]) => (
                <TableRow key={name}>
                  <TableCell title={j.description}>{name.replaceAll('_', ' ')}</TableCell>
                  <TableCell className="text-muted-foreground">{j.every.replace(', 0:00:00', '')}</TableCell>
                  <TableCell className="text-muted-foreground">{when(j.last_run)}</TableCell>
                  <TableCell>
                    {j.outcome && <Badge variant={j.outcome === 'ok' ? 'success' : 'destructive'}>{j.outcome}</Badge>}
                    {j.detail && <span className="ml-2 break-all text-xs text-muted-foreground">{j.detail}</span>}
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </div>
        <p className="mt-3 text-xs text-muted-foreground">
          Backups kept: {o.backups.count}{o.backups.latest && ` · latest ${o.backups.latest}`}
        </p>
      </Section>
      <Section title="Encryption"><Encryption e={o.memory_encryption || {}} /></Section>
      <Section title="Connectors" className="lg:col-span-2"><Connectors c={o.connectors} onRan={loadOverview} /></Section>
      <Section title="Vocabulary" className="lg:col-span-2"><Vocabulary /></Section>
    </div>
  )
}


// This memory's own encryption (D-060): built switched off; shown here, changed only by the operator for now.
function Encryption({ e }) {
  const on = !!e.locked_folder?.on
  return (
    <div className="space-y-1 text-sm" data-testid="memory-encryption">
      <p>
        <Badge variant={on ? 'success' : 'outline'}>{on ? 'on' : 'off'}</Badge>
        <span className="ml-2 text-muted-foreground">
          {on ? 'this memory is locked with its own key' : 'this memory is not locked with its own key (switched off until tested)'}
        </span>
      </p>
      {e.service && <p className="text-xs text-muted-foreground">Key service: {e.service}
        {e.testing_only && <b className="text-warning"> · testing only</b>}
        {e.has_key && e.reachable !== null && ` · ${e.reachable ? 'reachable' : 'not reachable'}`}</p>}
      {e.has_key && <p className="text-xs text-muted-foreground">Data key made
        {e.recovery_key_made_at && ` · recovery key made ${new Date(e.recovery_key_made_at).toLocaleDateString()}`}</p>}
      {e.problem && <p className="text-xs text-destructive">{e.problem}</p>}
    </div>
  )
}
