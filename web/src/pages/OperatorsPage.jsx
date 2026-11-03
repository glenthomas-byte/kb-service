// Operators (plan 13.3, D-038 item 6): every user's health from /api/admin/users — counts, what waits and for how
// long, failing jobs, errors in the last day, disk, last activity. No memory content. Reloads every minute.
import { useEffect, useState } from 'react'
import { api } from '@/lib/api'
import { day } from '@/lib/format'
import { Badge } from '@/components/ui/badge'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table'
import { Empty, ErrorAlert, Loading, Section } from '@/components/kb'

const age = (s) => {
  if (s == null) return '—'
  if (s < 90) return `${Math.round(s)} s`
  if (s < 5400) return `${Math.round(s / 60)} min`
  if (s < 172800) return `${Math.round(s / 3600)} h`
  return `${Math.round(s / 86400)} d`
}
const mb = (b) => `${(b / 1e6).toFixed(b < 1e7 ? 1 : 0)} MB`

function Row({ u }) {
  if (u.error) {
    return (
      <TableRow data-testid={`op-${u.user}`}>
        <TableCell className="font-medium">{u.user}</TableCell>
        <TableCell colSpan={8}><Badge variant="destructive">store would not open: {u.error}</Badge></TableCell>
      </TableRow>
    )
  }
  const counts = u.counts || {}
  const entries = Object.entries(counts).filter(([k]) => !['links', 'events', 'runs'].includes(k))
    .reduce((n, [, v]) => n + v, 0)
  const tasks = Object.values(u.ai_tasks || {})
  const waiting = tasks.reduce((n, t) => n + t.waiting, 0)
  const oldestTask = tasks.reduce((m, t) => Math.max(m, t.oldest_seconds), 0)
  const failing = Object.entries(u.jobs || {}).filter(([, j]) => j.failed_in_a_row > 0)
  const disk = Object.values(u.disk_bytes || {}).reduce((n, b) => n + b, 0)
  const messages = Object.values(u.messages || {}).reduce((n, v) => n + v, 0)
  return (
    <TableRow data-testid={`op-${u.user}`}>
      <TableCell className="font-medium">{u.user}</TableCell>
      <TableCell className="font-mono text-xs">{entries} · {counts.links || 0} · {messages}</TableCell>
      <TableCell>
        {waiting ? <span>{waiting} <span className="text-xs text-muted-foreground">oldest {age(oldestTask)}</span></span> : '—'}
        {oldestTask > 86400 && <Badge variant="warning" className="ml-1">over a day</Badge>}
      </TableCell>
      <TableCell>{age(u.inbox_oldest_seconds)}{u.inbox_oldest_seconds > 3600 && <Badge variant="warning" className="ml-1">old</Badge>}</TableCell>
      <TableCell>
        {failing.length ? failing.map(([n, j]) => (
          <Badge key={n} variant={j.failed_in_a_row >= 2 ? 'destructive' : 'warning'} className="mr-1">{n} ×{j.failed_in_a_row}</Badge>
        )) : <span className="text-muted-foreground">ok</span>}
        {!u.restore_check_ok && <Badge variant="destructive" className="ml-1">restore check failed</Badge>}
      </TableCell>
      <TableCell>{u.errors_last_day ? <Badge variant="destructive">{u.errors_last_day}</Badge> : '0'}</TableCell>
      <TableCell className="font-mono text-xs">{mb(disk)}</TableCell>
      <TableCell className="text-xs">{u.last_activity ? new Date(u.last_activity).toLocaleString() : 'never'}</TableCell>
      <TableCell className="text-xs">{u.last_backup ? day(u.last_backup) : <Badge variant="warning">none</Badge>}</TableCell>
    </TableRow>
  )
}

export default function OperatorsPage() {
  const [data, setData] = useState(null)
  const [error, setError] = useState(null)
  useEffect(() => {
    let live = true
    const load = () => api.adminUsers().then((d) => live && (setData(d), setError(null)), (e) => live && setError(e.message))
    load()
    const t = setInterval(load, 60000)
    return () => { live = false; clearInterval(t) }
  }, [])
  if (error) return <ErrorAlert error={error} />
  if (!data) return <Loading lines={6} />
  return (
    <Section title={`Users (${data.users.length})`}
      right={<span className="text-xs text-muted-foreground">data volume {Math.round(data.disk_used_fraction * 100)}% full</span>}>
      {data.users.length === 0 ? <Empty>No users yet.</Empty> : (
        <div className="overflow-x-auto">
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>User</TableHead><TableHead title="entries · facts · messages">Size</TableHead>
                <TableHead>AI tasks waiting</TableHead><TableHead>Inbox oldest</TableHead><TableHead>Jobs</TableHead>
                <TableHead>Errors (day)</TableHead><TableHead>Disk</TableHead><TableHead>Last activity</TableHead>
                <TableHead>Last backup</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>{data.users.map((u) => <Row key={u.user} u={u} />)}</TableBody>
          </Table>
        </div>
      )}
      <p className="mt-3 text-xs text-muted-foreground">Counts and ages only: no one's memory is shown here. Metrics for
        a monitoring system are at <code className="font-mono">/metrics</code>.</p>
    </Section>
  )
}
