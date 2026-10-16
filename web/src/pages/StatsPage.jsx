import { useEffect, useState } from 'react'
import { api } from '@/lib/api'
import { ErrorBox, Panel } from '@/components/kb'

function Table({ rows, cols }) {
  return (
    <table className="w-full text-sm">
      <thead>
        <tr className="text-left text-xs text-neutral-500">
          <th className="py-1 font-normal"></th>
          {cols.map((c) => <th key={c} className="py-1 text-right font-normal">{c}</th>)}
        </tr>
      </thead>
      <tbody>
        {rows.map(([label, vals]) => (
          <tr key={label} className="border-t border-neutral-800">
            <td className="py-1 text-neutral-300">{label}</td>
            {vals.map((v, i) => <td key={i} className="py-1 text-right font-mono text-neutral-200">{v ?? '–'}</td>)}
          </tr>
        ))}
      </tbody>
    </table>
  )
}

export default function StatsPage() {
  const [s, setS] = useState(null)
  const [error, setError] = useState(null)
  useEffect(() => { api.stats().then(setS).catch((e) => setError(e.message)) }, [])
  if (error) return <ErrorBox error={error} />
  if (!s) return <p className="text-sm text-neutral-500">Loading…</p>

  const domains = Object.keys(s.by_domain).sort()
  const keys = [...new Set(domains.flatMap((d) => Object.keys(s.by_domain[d])))]
  const g = s.graph
  return (
    <div className="space-y-4">
      <h2 className="text-lg font-semibold">Measurements <span className="text-sm font-normal text-neutral-500">mode: {s.mode}</span></h2>
      <div className="grid gap-4 lg:grid-cols-2">
        <Panel title="By domain">
          <Table cols={domains} rows={keys.map((k) => [k, domains.map((d) => s.by_domain[d][k])])} />
        </Panel>
        <Panel title="Graph">
          <Table cols={['count']} rows={[
            ['things', [g.entities]], ['facts — current', [g.links_active]], ['facts — ended', [g.links_ended]],
            ['facts — never true', [g.links_retracted]], ['encounters', [g.events]],
            ['suspected duplicates', [g.suspected_duplicates]], ['answers given', [s.answers]],
            ...Object.entries(g.by_type).sort((a, b) => b[1] - a[1]).map(([t, n]) => [`  ${t}`, [n]]),
          ]} />
        </Panel>
        <Panel title="Flags by domain">
          <Table cols={Object.keys(s.flags_by_domain).sort()}
            rows={[...new Set(Object.values(s.flags_by_domain).flatMap(Object.keys))].map((f) =>
              [f, Object.keys(s.flags_by_domain).sort().map((d) => s.flags_by_domain[d][f])])} />
        </Panel>
        <Panel title="Tokens used (task : model)">
          <Table cols={['tokens']} rows={Object.entries(s.tokens_by_task_model).sort((a, b) => b[1] - a[1])
            .map(([k, v]) => [k, [v.toLocaleString()]])} />
        </Panel>
      </div>
    </div>
  )
}
