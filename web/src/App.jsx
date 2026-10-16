import { useEffect } from 'react'
import { useKb } from '@/store/kb'
import { Badge } from '@/components/ui/badge'
import { Tabs, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { Toaster } from '@/components/ui/sonner'
import { Alert, AlertDescription } from '@/components/ui/alert'
import { SourceDialog } from '@/components/kb'
import TraceDialog from '@/components/TraceDialog'
import AskPage from '@/pages/AskPage'
import CapturePage from '@/pages/CapturePage'
import ReviewPage from '@/pages/ReviewPage'
import DuplicatesPage from '@/pages/DuplicatesPage'
import BrowsePage from '@/pages/BrowsePage'
import StatsPage from '@/pages/StatsPage'
import TracesPage from '@/pages/TracesPage'

const PAGES = [
  { id: 'ask',        label: 'Ask',        Comp: AskPage },
  { id: 'capture',    label: 'Capture',    Comp: CapturePage },
  { id: 'review',     label: 'Review',     Comp: ReviewPage },
  { id: 'duplicates', label: 'Duplicates', Comp: DuplicatesPage },
  { id: 'browse',     label: 'Browse',     Comp: BrowsePage },
  { id: 'traces',     label: 'Traces',     Comp: TracesPage },
  { id: 'stats',      label: 'Stats',      Comp: StatsPage },
]

export default function App() {
  const { tab, setTab, health, backendDown, refreshHealth, wsStatus, initSocket } = useKb()

  useEffect(() => { initSocket() }, [initSocket])

  // Poll so a backend that dies mid-session shows up straight away.
  useEffect(() => {
    refreshHealth()
    const t = setInterval(refreshHealth, 30000)
    return () => clearInterval(t)
  }, [refreshHealth])

  const Active = PAGES.find((p) => p.id === tab).Comp
  const dot = backendDown ? 'bg-destructive' : health ? 'bg-success' : 'bg-warning'
  const label = backendDown
    ? 'backend offline (:8765)'
    : health ? `${health.entities} things · ${health.sources} messages · mode ${health.mode}` : 'checking…'

  return (
    <div className="min-h-screen">
      <div className="h-1 w-full bg-gradient-to-r from-fuchsia-500 via-amber-400 to-cyan-400" />

      <header className="border-b">
        <div className="mx-auto flex max-w-[1400px] flex-wrap items-center gap-6 px-6 py-3">
          <h1 className="text-sm font-semibold tracking-tight">kb-proto</h1>
          <Tabs value={tab} onValueChange={setTab}>
            <TabsList className="h-auto flex-wrap">
              {PAGES.map((p) => (
                <TabsTrigger key={p.id} value={p.id}>
                  {p.label}
                  {p.id === 'review' && health?.open_reviews > 0 && <Badge variant="accent" className="px-1 py-0">{health.open_reviews}</Badge>}
                </TabsTrigger>
              ))}
            </TabsList>
          </Tabs>
          <div className="ml-auto flex items-center gap-2 text-xs">
            <span className={`h-2 w-2 rounded-full ${dot}`} />
            <span className={backendDown ? 'text-destructive' : 'text-muted-foreground'} data-testid="health">{label}</span>
            <Badge variant={wsStatus === 'open' ? 'success' : 'warning'} data-testid="ws"
              title="WebSocket: live request traces">{wsStatus === 'open' ? 'live' : `ws ${wsStatus}`}</Badge>
          </div>
        </div>
      </header>

      {backendDown && (
        <div className="mx-auto max-w-[1400px] px-6 pt-4">
          <Alert variant="destructive">
            <AlertDescription>
              <b>Backend offline.</b> Start it with <code className="font-mono">kb-service/prototype/run.sh</code>
            </AlertDescription>
          </Alert>
        </div>
      )}

      <main className="mx-auto max-w-[1400px] px-6 py-6">
        <Active />
      </main>
      <SourceDialog />
      <TraceDialog />
      <Toaster position="bottom-right" />
    </div>
  )
}
