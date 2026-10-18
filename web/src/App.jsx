import { useEffect } from 'react'
import { LogOut } from 'lucide-react'
import { useKb } from '@/store/kb'
import { href, useRoute } from '@/lib/route'
import { cn } from '@/lib/utils'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Toaster } from '@/components/ui/sonner'
import { Alert, AlertDescription } from '@/components/ui/alert'
import SignInPage from '@/pages/SignInPage'
import StatusPage from '@/pages/StatusPage'
import { Coming } from '@/pages/Coming'

// The pages (plan 11.1). `count` picks the header badge from the overview.
const PAGES = [
  { id: 'review',   label: 'To review', count: (o) => (o.waiting?.total || 0) + (o.unconfirmed_claims || 0),
    Comp: () => <Coming step={2} what="Everything waiting for you: possible duplicates, new types, “never true”, changes to your own facts, and unconfirmed claims grouped by thread." /> },
  { id: 'memory',   label: 'Memory',
    Comp: () => <Coming step={3} what="Search and browse your entries; each entry with its details, facts, events and fix buttons." /> },
  { id: 'timeline', label: 'Timeline',
    Comp: () => <Coming step={4} what="What happened, is planned or recurs, for everyone or one entry." /> },
  { id: 'messages', label: 'Messages',
    Comp: () => <Coming step={4} what="Search your original messages, see what was taken from each, write a note." /> },
  { id: 'answers',  label: 'Answers',
    Comp: () => <Coming step={5} what="The answers your AI recorded, with their citations and the path each took." /> },
  { id: 'activity', label: 'Activity',
    Comp: () => <Coming step={5} what="Every request as it happens, step by step." /> },
  { id: 'status',   label: 'Status', count: (o) => Object.values(o.ai_tasks || {}).reduce(
    (n, by) => n + (by.waiting || 0), 0), countTitle: 'AI tasks waiting for your AI', Comp: StatusPage },
]
// later steps add the pages that open from these (entry, answer, message, trace)
const ALIASES = { entry: 'memory', answer: 'answers', message: 'messages', trace: 'activity' }

export default function App() {
  const { init, health, backendDown, needToken, overview, user, wsStatus, signOut } = useKb()
  const { page } = useRoute()
  useEffect(() => { init() }, [init])

  const active = PAGES.find((p) => p.id === (ALIASES[page] || page)) || PAGES[0]
  const Active = active.Comp

  return (
    <div className="min-h-screen">
      <div className="h-1 w-full bg-gradient-to-r from-fuchsia-500 via-amber-400 to-cyan-400" />
      <header className="border-b">
        <div className="mx-auto flex max-w-[1400px] flex-wrap items-center gap-x-6 gap-y-2 px-4 py-3 sm:px-6">
          <a href={href('review')} className="text-sm font-semibold tracking-tight">memory</a>
          {!needToken && (
            <nav className="flex flex-wrap gap-1" data-testid="nav">
              {PAGES.map((p) => {
                const n = overview && p.count ? p.count(overview) : 0
                return (
                  <a key={p.id} href={href(p.id)} data-testid={`nav-${p.id}`}
                    className={cn('flex items-center gap-1.5 rounded-md px-2.5 py-1 text-sm transition',
                      active.id === p.id ? 'bg-secondary text-foreground' : 'text-muted-foreground hover:text-foreground')}>
                    {p.label}
                    {n > 0 && <Badge variant="accent" className="px-1 py-0" title={p.countTitle}>{n}</Badge>}
                  </a>
                )
              })}
            </nav>
          )}
          <div className="ml-auto flex items-center gap-2 text-xs text-muted-foreground">
            {user && <span data-testid="user">{user}</span>}
            {!needToken && (
              <Badge variant={wsStatus === 'open' ? 'success' : 'warning'} data-testid="ws"
                title="Live connection: requests appear as they happen">{wsStatus === 'open' ? 'live' : wsStatus}</Badge>
            )}
            {health?.auth === 'token' && !needToken && (
              <Button variant="ghost" size="sm" onClick={signOut} title="Sign out of this browser">
                <LogOut className="h-4 w-4" />
              </Button>
            )}
          </div>
        </div>
      </header>

      {backendDown && (
        <div className="mx-auto max-w-[1400px] px-4 pt-4 sm:px-6">
          <Alert variant="destructive">
            <AlertDescription>
              <b>The memory server is not answering.</b> Start it with <code className="font-mono">kb serve</code>, then reload.
            </AlertDescription>
          </Alert>
        </div>
      )}

      <main className="mx-auto max-w-[1400px] px-4 py-6 sm:px-6">
        {needToken ? <SignInPage /> : <Active />}
      </main>
      <Toaster position="bottom-right" />
    </div>
  )
}
