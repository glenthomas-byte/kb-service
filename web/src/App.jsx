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
import HomePage from '@/pages/HomePage'
import HomePlusPage from '@/pages/HomePlusPage'
import RequestPage from '@/pages/RequestPage'
import { ActivityPage, TracePage } from '@/pages/ActivityPage'
import { AnswerPage, AnswersPage } from '@/pages/AnswersPage'
import EntryPage from '@/pages/EntryPage'
import MemoryPage from '@/pages/MemoryPage'
import MessagePage from '@/pages/MessagePage'
import MessagesPage from '@/pages/MessagesPage'
import ReviewPage from '@/pages/ReviewPage'
import SourcesPage from '@/pages/SourcesPage'
import TimelinePage from '@/pages/TimelinePage'
import StatusPage from '@/pages/StatusPage'
import OperatorsPage from '@/pages/OperatorsPage'
import AccessPage from '@/pages/AccessPage'

// The pages (plan 11.1). `count` picks the header badge from the overview.
const PAGES = [
  { id: 'homeplus', label: 'Home+', Comp: HomePlusPage },
  { id: 'home',     label: 'Home', Comp: HomePage },
  { id: 'review',   label: 'To review', count: (o) => (o.waiting?.total || 0) + (o.unconfirmed_claims || 0),
    Comp: ReviewPage },
  { id: 'memory',   label: 'Memory', Comp: MemoryPage },
  { id: 'timeline', label: 'Timeline', Comp: TimelinePage },
  { id: 'messages', label: 'Messages', Comp: MessagesPage },
  { id: 'answers',  label: 'Answers', Comp: AnswersPage },
  { id: 'connectors', label: 'Connectors', Comp: SourcesPage },
  { id: 'activity', label: 'Activity', Comp: ActivityPage },
  { id: 'access',   label: 'Access', Comp: AccessPage },
  { id: 'status',   label: 'Status', count: (o) => Object.values(o.ai_tasks || {}).reduce(
    (n, by) => n + (by.waiting || 0), 0), countTitle: 'AI tasks waiting for your AI', Comp: StatusPage },
]
// every user's health (plan 13.3): an operator token sees only this; in local mode this computer runs it
const OPERATORS = { id: 'operators', label: 'Operators', Comp: OperatorsPage }
// pages that open from those: shown under their menu item
const SUBPAGES = { request: ['home', RequestPage], entry: ['memory', EntryPage], message: ['messages', MessagePage], answer: ['answers', AnswerPage],
  trace: ['activity', TracePage] }

export default function App() {
  const { init, health, backendDown, needToken, overview, user, wsStatus, signOut, operator, users, canSwitch,
    switchUser } = useKb()
  const { page } = useRoute()
  useEffect(() => { init() }, [init])

  const pages = operator ? [OPERATORS] : health?.auth === 'local' ? [...PAGES, OPERATORS] : PAGES
  const [parent, Sub] = (!operator && SUBPAGES[page]) || []
  const active = pages.find((p) => p.id === (parent || page)) || pages[0]
  const Active = Sub || active.Comp

  return (
    <div className="min-h-screen">
      <div className="h-1 w-full bg-gradient-to-r from-fuchsia-500 via-amber-400 to-cyan-400" />
      <header className="border-b">
        <div className="mx-auto flex max-w-[1400px] flex-wrap items-center gap-x-6 gap-y-2 px-4 py-3 sm:px-6">
          <a href={href('homeplus')} className="text-sm font-semibold tracking-tight">memory</a>
          {!needToken && (
            <nav className="flex flex-wrap gap-1" data-testid="nav">
              {pages.map((p) => {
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
            {user && canSwitch && users.length > 1 ? (
              <select data-testid="user" value={user} title="Whose memory to show (this computer only)"
                className="h-7 rounded-md border bg-transparent px-1.5 text-xs text-foreground"
                onChange={(e) => switchUser(e.target.value)}>
                {users.map((u) => <option key={u} value={u}>{u}</option>)}
              </select>
            ) : user && <span data-testid="user">{user}</span>}
            {!needToken && !operator && (
              <Badge variant={wsStatus === 'open' ? 'success' : 'warning'} data-testid="ws"
                title="Live connection: requests appear as they happen">{wsStatus === 'open' ? 'live' : wsStatus}</Badge>
            )}
            {(health?.auth === 'token' || health?.auth === 'google') && !needToken && (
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
        {needToken ? <SignInPage /> : <Active key={user} />}
      </main>
      <Toaster position="bottom-right" />
    </div>
  )
}
