// The memsync run (D-053): running or not, a Stop button, the last run's summary. Used on Sources and Home+.
import { useCallback, useEffect, useState } from 'react'
import { toast } from 'sonner'
import { Square } from 'lucide-react'
import { api } from '@/lib/api'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Empty, Loading } from '@/components/kb'

const when = (iso) => (iso ? new Date(iso).toLocaleString() : 'never')

export function SyncStatus({ compact = false, onChange }) {
  const [s, setS] = useState(null)
  const [busy, setBusy] = useState(false)
  const load = useCallback(() => api.sync({ action: 'status' }).then(setS, () => null), [])
  useEffect(() => {
    load()
    const t = setInterval(load, 15000)                        // a running sync is watched every 15 s
    return () => clearInterval(t)
  }, [load])
  const stop = async () => {
    setBusy(true)
    try { await api.sync({ action: 'stop' }); toast.success('Stop requested: it stops after the task in hand'); load(); onChange?.() }
    catch (e) { toast.error(e.message) } finally { setBusy(false) }
  }
  if (!s) return compact ? null : <Loading lines={2} />
  const st = s.state
  if (compact) {
    if (!s.running) return null
    return (
      <div className="flex flex-wrap items-center gap-2 rounded-md border border-info/40 bg-info/10 px-3 py-2 text-sm" data-testid="sync-banner">
        <span><b>memsync running</b>{st.by ? ` in ${st.by}` : ''} since {when(st.started_at)}
          {st.stop_requested && ' · stopping after the task in hand'}</span>
        {!st.stop_requested && <Button size="sm" variant="secondary" className="ml-auto h-7" onClick={stop} disabled={busy}
          data-testid="sync-stop"><Square className="h-3 w-3" /> Stop</Button>}
      </div>
    )
  }
  return (
    <div className="space-y-2 text-sm" data-testid="sync-status">
      {s.running ? (
        <div className="flex flex-wrap items-center gap-2">
          <Badge variant="accent">running</Badge>
          <span>{st.by ? `in ${st.by}, ` : ''}since {when(st.started_at)}{st.stop_requested && ' · stopping after the task in hand'}</span>
          {!st.stop_requested && <Button size="sm" variant="secondary" className="ml-auto" onClick={stop} disabled={busy}
            data-testid="sync-stop"><Square className="h-3 w-3" /> Stop</Button>}
        </div>
      ) : st.run_id ? (
        <div className="space-y-1">
          <div>Last run: {when(st.started_at)} → {st.finished_at ? when(st.finished_at) : 'did not finish'}
            {st.summary?.stopped && <Badge variant="outline" className="ml-2">stopped</Badge>}</div>
          {st.summary?.pulled && (
            <div className="text-muted-foreground">Pulled: {Object.entries(st.summary.pulled).map(([k, v]) => `${k} ${v}`).join(' · ')}</div>
          )}
          {st.summary?.skipped?.length > 0 && <div className="text-muted-foreground">Skipped: {st.summary.skipped.join('; ')}</div>}
        </div>
      ) : <Empty>No sync has run yet.</Empty>}
      <p className="text-xs text-muted-foreground">
        To pull every source and process what comes in, type <code className="font-mono">/memsync</code> in an AI app
        connected to this memory (e.g. Claude Code). <code className="font-mono">/memstop</code> or the Stop button stops it.
      </p>
    </div>
  )
}

