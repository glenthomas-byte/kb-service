import { useEffect } from 'react'
import { useKb } from '@/store/kb'
import { cn } from '@/lib/utils'
import { Badge } from '@/components/ui/badge'
import { Checkbox } from '@/components/ui/checkbox'
import { Label } from '@/components/ui/label'
import { ScrollArea } from '@/components/ui/scroll-area'
import { ErrorAlert, Flags, Loading, ProposalView } from '@/components/kb'

export default function ReviewPage() {
  const { queue, onlyB, showDecided, setOnlyB, setShowDecided, loadQueue, proposalId, proposal, selectProposal } = useKb()
  // filtered here, not in a selector: a selector returning a new array each time would re-render forever
  const items = (queue?.items || []).filter((i) => !onlyB || i.needs_review_b)
  const error = useKb((s) => s.errors.queue || s.errors.proposal)
  useEffect(() => { loadQueue() }, [loadQueue])

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-4">
        <h2 className="text-lg font-semibold">Review</h2>
        {queue && (
          <span className="text-sm text-muted-foreground">
            {queue.total_needing_review_plan_policy} held under the plan&apos;s policy ·{' '}
            <span className="text-primary">{queue.total_needing_review_option_b} under option B</span>
          </span>
        )}
        <div className="ml-auto flex items-center gap-2">
          <Checkbox id="onlyb" checked={onlyB} onCheckedChange={(v) => setOnlyB(!!v)} />
          <Label htmlFor="onlyb" className="text-xs text-muted-foreground">risky items only (D-015)</Label>
        </div>
        <div className="flex items-center gap-2">
          <Checkbox id="decided" checked={showDecided} onCheckedChange={(v) => setShowDecided(!!v)} />
          <Label htmlFor="decided" className="text-xs text-muted-foreground">include decided</Label>
        </div>
      </div>
      <ErrorAlert error={error} />

      <div className="grid gap-4 lg:grid-cols-[360px_1fr]">
        <ScrollArea className="h-[75vh] pr-2">
          <ul className="space-y-1" data-testid="review-list">
            {items.map((i) => (
              <li key={i.id}>
                <button onClick={() => selectProposal(i.id)}
                  className={cn('w-full rounded-md border px-3 py-2 text-left transition',
                    proposalId === i.id ? 'border-primary bg-card' : 'hover:bg-card/60')}>
                  <div className="flex items-center gap-2 text-sm">
                    <span className="truncate">{i.source}</span>
                    {i.decision && <Badge variant="success">{i.decision}</Badge>}
                    <span className="ml-auto shrink-0 text-xs text-muted-foreground">{i.received_at}</span>
                  </div>
                  <div className="mt-1 flex flex-wrap items-center gap-1 text-xs text-muted-foreground">
                    <span>{i.domain} · {i.entities} things · {i.links} facts{i.invalidations ? ` · ${i.invalidations} changes` : ''}</span>
                    {i.needs_review_b && <Badge variant="accent">B</Badge>}
                  </div>
                  <div className="mt-1"><Flags flags={i.flags} /></div>
                </button>
              </li>
            ))}
            {queue && !items.length && <li className="text-sm text-muted-foreground">Nothing waiting.</li>}
            {!queue && <Loading lines={6} />}
          </ul>
        </ScrollArea>
        <div>
          {proposal ? <ProposalView proposal={proposal} />
            : proposalId ? <Loading lines={8} />
            : <p className="text-sm text-muted-foreground">Pick an item on the left.</p>}
        </div>
      </div>
    </div>
  )
}
