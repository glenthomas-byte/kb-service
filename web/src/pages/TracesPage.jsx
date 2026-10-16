import { useEffect } from 'react'
import { useKb } from '@/store/kb'
import { cn } from '@/lib/utils'
import { Badge } from '@/components/ui/badge'
import { ScrollArea } from '@/components/ui/scroll-area'
import { ErrorAlert, Loading } from '@/components/kb'
import TraceView from '@/components/TraceView'

export default function TracesPage() {
  const { traceList, loadTraces, selectedTraceId, openTrace, wsStatus } = useKb()
  const trace = useKb((s) => (s.selectedTraceId ? s.traces[s.selectedTraceId] : null))
  const error = useKb((s) => s.errors.traces || s.errors.trace)
  useEffect(() => { loadTraces() }, [loadTraces])

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-3">
        <h2 className="text-lg font-semibold">Traces</h2>
        <span className="text-sm text-muted-foreground">
          The exact path each request took. {wsStatus === 'open'
            ? 'New requests from any channel (web, REST, MCP) appear here live.'
            : 'Live updates paused — WebSocket not connected.'}
        </span>
      </div>
      <ErrorAlert error={error} />
      <div className="grid gap-4 lg:grid-cols-[340px_1fr]">
        <ScrollArea className="h-[78vh] pr-2">
          <ul className="space-y-1" data-testid="trace-list">
            {traceList?.map((t) => (
              <li key={t.id}>
                <button onClick={() => openTrace(t.id)}
                  className={cn('w-full rounded-md border px-3 py-2 text-left transition',
                    selectedTraceId === t.id ? 'border-primary bg-card' : 'hover:bg-card/60')}>
                  <div className="flex items-center gap-2 text-sm">
                    <Badge>{t.kind}</Badge>
                    <span className="truncate">{t.inputs?.question || t.inputs?.text}</span>
                  </div>
                  <div className="mt-1 flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
                    <span>via {t.channel}</span>
                    <span>{t.started_at?.slice(5, 19).replace('T', ' ')}</span>
                    <span>{Math.round(t.duration_ms)} ms</span>
                    <span>{t.steps} steps</span>
                    {t.status !== 'ok' && <Badge variant={t.status === 'running' ? 'warning' : 'destructive'}>{t.status}</Badge>}
                  </div>
                </button>
              </li>
            ))}
            {traceList && !traceList.length && <li className="text-sm text-muted-foreground">No traces yet — ask or capture something.</li>}
            {!traceList && <Loading lines={8} />}
          </ul>
        </ScrollArea>
        <div>
          {trace ? <TraceView trace={trace} />
            : selectedTraceId ? <Loading lines={10} />
            : <p className="text-sm text-muted-foreground">Pick a trace on the left.</p>}
        </div>
      </div>
    </div>
  )
}
