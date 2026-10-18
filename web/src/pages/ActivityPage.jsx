// Activity (plan 11.1): every request for this memory — from the web, the owner's AI (MCP), scripts, the scheduler
// — newest first (`recent_traces`), updated live from the WebSocket; one request step by step (`get_trace`, the
// prototype's trace view). Addresses: #/activity, #/trace/<id>.
import { useEffect, useMemo, useState } from 'react'
import { useKb } from '@/store/kb'
import { api } from '@/lib/api'
import { href, useRoute } from '@/lib/route'
import { cn } from '@/lib/utils'
import { Badge } from '@/components/ui/badge'
import { Empty, ErrorAlert, Loading, Section } from '@/components/kb'
import TraceView from '@/components/TraceView'

const CHANNEL = { rest: 'API', mcp: 'your AI', ws: 'web (live)', web: 'web', scheduler: 'scheduler', internal: 'internal', cli: 'command line' }
const time = (iso) => new Date(iso).toLocaleTimeString()
const STATUS = { ok: 'success', error: 'destructive', running: 'info' }

export function ActivityPage() {
  const live = useKb((s) => s.live)
  const [initial, setInitial] = useState(null)
  const [error, setError] = useState(null)
  const [hideReads, setHideReads] = useState(false)
  useEffect(() => { api.traces({ limit: 100 }).then(setInitial, setError) }, [])

  // the list fetched once, then every trace start / end from the live feed folded in (newest first)
  const rows = useMemo(() => {
    const by = new Map((initial || []).map((t) => [t.id, t]))
    for (const ev of [...live].reverse()) {
      if ((ev.type === 'trace_start' || ev.type === 'trace_end') && ev.trace) by.set(ev.trace.id, { ...by.get(ev.trace.id), ...ev.trace })
    }
    return [...by.values()].sort((a, b) => (a.started_at < b.started_at ? 1 : -1))
  }, [initial, live])
  const shown = hideReads ? rows.filter((t) => (t.inputs?.method || 'POST') !== 'GET') : rows

  if (error) return <ErrorAlert error={error} />
  if (!initial) return <Loading lines={10} />
  return (
    <div className="mx-auto max-w-5xl space-y-3">
      <div className="flex items-center gap-3 text-sm text-muted-foreground">
        <span>New requests appear as they happen.</span>
        <label className="ml-auto flex items-center gap-1.5">
          <input type="checkbox" checked={hideReads} onChange={(e) => setHideReads(e.target.checked)} /> only changes
        </label>
      </div>
      <Section>
        <ul className="divide-y divide-border/60" data-testid="trace-list">
          {shown.map((t) => (
            <li key={t.id}>
              <a href={href('trace', t.id)} className="flex flex-wrap items-baseline gap-x-3 py-1.5 text-sm hover:bg-card/60">
                <span className="w-20 shrink-0 font-mono text-xs text-muted-foreground">{time(t.started_at)}</span>
                <span className="font-medium">{t.kind}</span>
                <span className="text-xs text-muted-foreground">{CHANNEL[t.channel] || t.channel}</span>
                <Badge variant={STATUS[t.status] || 'outline'}>{t.status}</Badge>
                {t.error && <span className="min-w-0 truncate text-xs text-destructive">{t.error}</span>}
                <span className="ml-auto text-xs text-muted-foreground">
                  {typeof t.steps === 'number' && `${t.steps} steps · `}{t.duration_ms != null && `${Math.round(t.duration_ms)} ms`}
                </span>
              </a>
            </li>
          ))}
          {!shown.length && <li><Empty>Nothing yet.</Empty></li>}
        </ul>
      </Section>
    </div>
  )
}

export function TracePage() {
  const [id] = useRoute().args
  const live = useKb((s) => s.live)
  const [t, setT] = useState(null)
  const [error, setError] = useState(null)
  const ended = live.some((ev) => ev.trace_id === id && ev.type === 'trace_end')
  useEffect(() => {
    let on = true
    api.trace(id).then((r) => on && setT(r), (e) => on && setError(e))
    return () => { on = false }
  }, [id, ended])                                   // a running request is loaded again when it finishes
  if (error) return <ErrorAlert error={error} />
  if (!t) return <Loading lines={10} />
  return (
    <div className={cn('mx-auto max-w-6xl space-y-3')}>
      <p className="text-sm text-muted-foreground">
        <a href={href('activity')} className="text-info hover:underline">Activity</a> · {new Date(t.started_at).toLocaleString()} · {CHANNEL[t.channel] || t.channel}
        {t.inputs?.path && <> · <code className="font-mono text-xs">{t.inputs.method} {t.inputs.path}</code></>}
      </p>
      <TraceView trace={t} />
    </div>
  )
}
