import { useCallback, useEffect, useState } from 'react'
import AskPage from '@/pages/AskPage'
import CapturePage from '@/pages/CapturePage'
import ReviewPage from '@/pages/ReviewPage'
import DuplicatesPage from '@/pages/DuplicatesPage'
import BrowsePage from '@/pages/BrowsePage'
import StatsPage from '@/pages/StatsPage'
import { Nav, SourceModal } from '@/components/kb'
import { api } from '@/lib/api'

const TABS = [
  { id: 'ask',        label: 'Ask',        Comp: AskPage },
  { id: 'capture',    label: 'Capture',    Comp: CapturePage },
  { id: 'review',     label: 'Review',     Comp: ReviewPage },
  { id: 'duplicates', label: 'Duplicates', Comp: DuplicatesPage },
  { id: 'browse',     label: 'Browse',     Comp: BrowsePage },
  { id: 'stats',      label: 'Stats',      Comp: StatsPage },
]

export default function App() {
  const [tab, setTab] = useState('ask')
  const [health, setHealth] = useState(null)
  const [down, setDown] = useState(false)
  const [entityId, setEntityId] = useState(null)
  const [sourceId, setSourceId] = useState(null)

  const refresh = useCallback(() => {
    api.health().then((h) => { setHealth(h); setDown(false) })
       .catch(() => { setDown(true); setHealth(null) })
  }, [])

  // Poll so a backend that dies mid-session shows up straight away.
  useEffect(() => {
    refresh()
    const t = setInterval(refresh, 30000)
    return () => clearInterval(t)
  }, [refresh])

  const nav = {
    openEntity: (id) => { setEntityId(id); setTab('browse') },
    openSource: (id) => setSourceId(id),
  }

  const Active = TABS.find((t) => t.id === tab).Comp
  const dot = down ? 'bg-red-500' : health ? 'bg-emerald-500' : 'bg-amber-500'
  const label = down
    ? 'backend offline (:8765)'
    : health ? `${health.entities} things · ${health.sources} messages · mode ${health.mode}` : 'checking…'

  return (
    <Nav.Provider value={nav}>
      <div className="min-h-screen bg-neutral-950 font-sans text-neutral-100 antialiased">
        <div className="h-1 w-full bg-gradient-to-r from-fuchsia-500 via-amber-400 to-cyan-400" />

        <header className="border-b border-neutral-800">
          <div className="mx-auto flex max-w-[1400px] flex-wrap items-center gap-6 px-6 py-3">
            <h1 className="text-sm font-semibold tracking-tight">kb-proto</h1>
            <nav className="flex flex-wrap gap-1">
              {TABS.map((t) => (
                <button key={t.id} onClick={() => setTab(t.id)}
                  className={`rounded px-3 py-1.5 text-sm transition ${
                    tab === t.id
                      ? 'bg-neutral-800 text-neutral-100'
                      : 'text-neutral-400 hover:bg-neutral-900 hover:text-neutral-200'}`}>
                  {t.label}
                  {t.id === 'review' && health?.open_reviews > 0 && (
                    <span className="ml-1.5 rounded bg-fuchsia-900/60 px-1.5 text-[11px] text-fuchsia-200">{health.open_reviews}</span>
                  )}
                </button>
              ))}
            </nav>
            <div className="ml-auto flex items-center gap-2 text-xs">
              <span className={`h-2 w-2 rounded-full ${dot}`} />
              <span className={down ? 'text-red-400' : 'text-neutral-500'}>{label}</span>
            </div>
          </div>
        </header>

        {down && (
          <div className="border-b border-red-900 bg-red-950/40 px-6 py-3">
            <p className="mx-auto max-w-[1400px] text-sm text-red-200">
              <b>Backend offline.</b> Start it with{' '}
              <code className="font-mono text-red-300">cd prototype && .venv/bin/uvicorn server:app --port 8765</code>
            </p>
          </div>
        )}

        <main className="mx-auto max-w-[1400px] px-6 py-6">
          <Active onChanged={refresh} entityId={entityId} />
        </main>
        <SourceModal id={sourceId} onClose={() => setSourceId(null)} />
      </div>
    </Nav.Provider>
  )
}
