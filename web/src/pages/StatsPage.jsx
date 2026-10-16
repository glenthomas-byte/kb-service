import { useEffect } from 'react'
import { useKb } from '@/store/kb'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table'
import { ErrorAlert, Loading, Section } from '@/components/kb'

function Grid({ rows, cols }) {
  return (
    <Table>
      <TableHeader>
        <TableRow>
          <TableHead />
          {cols.map((c) => <TableHead key={c} className="text-right">{c}</TableHead>)}
        </TableRow>
      </TableHeader>
      <TableBody>
        {rows.map(([label, vals]) => (
          <TableRow key={label}>
            <TableCell className="text-muted-foreground">{label}</TableCell>
            {vals.map((v, i) => <TableCell key={i} className="text-right font-mono">{v ?? '–'}</TableCell>)}
          </TableRow>
        ))}
      </TableBody>
    </Table>
  )
}

export default function StatsPage() {
  const { stats: s, loadStats } = useKb()
  const error = useKb((st) => st.errors.stats)
  useEffect(() => { loadStats() }, [loadStats])
  if (error) return <ErrorAlert error={error} />
  if (!s) return <Loading lines={10} />

  const domains = Object.keys(s.by_domain).sort()
  const keys = [...new Set(domains.flatMap((d) => Object.keys(s.by_domain[d])))]
  const flagDomains = Object.keys(s.flags_by_domain).sort()
  const g = s.graph
  return (
    <div className="space-y-4">
      <h2 className="text-lg font-semibold">Measurements <span className="text-sm font-normal text-muted-foreground">mode: {s.mode}</span></h2>
      <div className="grid gap-4 lg:grid-cols-2">
        <Section title="By domain">
          <Grid cols={domains} rows={keys.map((k) => [k, domains.map((d) => s.by_domain[d][k])])} />
        </Section>
        <Section title="Graph">
          <Grid cols={['count']} rows={[
            ['things', [g.entities]], ['facts — current', [g.links_active]], ['facts — ended', [g.links_ended]],
            ['facts — never true', [g.links_retracted]], ['encounters', [g.events]],
            ['suspected duplicates', [g.suspected_duplicates]], ['answers given', [s.answers]],
            ...Object.entries(g.by_type).sort((a, b) => b[1] - a[1]).map(([t, n]) => [`· ${t}`, [n]]),
          ]} />
        </Section>
        <Section title="Flags by domain">
          <Grid cols={flagDomains}
            rows={[...new Set(Object.values(s.flags_by_domain).flatMap(Object.keys))].map((f) =>
              [f, flagDomains.map((d) => s.flags_by_domain[d][f])])} />
        </Section>
        <Section title="Tokens used (task : model)">
          <Grid cols={['tokens']} rows={Object.entries(s.tokens_by_task_model).sort((a, b) => b[1] - a[1])
            .map(([k, v]) => [k, [v.toLocaleString()]])} />
        </Section>
      </div>
    </div>
  )
}
