// Status (plan 11.1): what this memory holds, what waits for the owner and their AI, background jobs, backups.
import { useKb } from '@/store/kb'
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

export default function StatusPage() {
  const { overview: o, overviewError } = useKb()
  if (overviewError) return <ErrorAlert error={overviewError} />
  if (!o) return <Loading lines={8} />
  const entries = Object.values(o.entries).reduce((a, b) => a + b, 0)
  const tasks = Object.entries(o.ai_tasks).flatMap(([kind, by]) => Object.entries(by).map(([st, n]) => [`${kind} ${st}`, n]))
  return (
    <div className="grid grid-cols-1 gap-4 lg:grid-cols-2 [&>*]:min-w-0">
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
    </div>
  )
}
