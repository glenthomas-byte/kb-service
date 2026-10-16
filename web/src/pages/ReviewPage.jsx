import { useCallback, useEffect, useState } from 'react'
import { api } from '@/lib/api'
import { Badge, ErrorBox, Flags, ProposalView } from '@/components/kb'

export default function ReviewPage({ onChanged }) {
  const [queue, setQueue] = useState(null)
  const [onlyB, setOnlyB] = useState(false)
  const [showDecided, setShowDecided] = useState(false)
  const [selected, setSelected] = useState(null)
  const [proposal, setProposal] = useState(null)
  const [error, setError] = useState(null)

  const load = useCallback(() => {
    api.review({ limit: 200, include_decided: showDecided }).then(setQueue).catch((e) => setError(e.message))
  }, [showDecided])
  useEffect(() => { load() }, [load])

  useEffect(() => {
    if (!selected) { setProposal(null); return }
    api.proposal(selected).then(setProposal).catch((e) => setError(e.message))
  }, [selected])

  const items = (queue?.items || []).filter((i) => !onlyB || i.needs_review_b)

  function decided(p) {
    setProposal(p); load(); onChanged?.()
    // move on to the next undecided item
    const next = items.find((i) => i.id !== p.id && !i.decision)
    if (next && !showDecided) setSelected(next.id)
  }

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-4">
        <h2 className="text-lg font-semibold">Review</h2>
        {queue && (
          <span className="text-sm text-neutral-400">
            {queue.total_needing_review_plan_policy} held under the plan's policy ·{' '}
            <span className="text-fuchsia-300">{queue.total_needing_review_option_b} under option B</span>
          </span>
        )}
        <label className="ml-auto flex items-center gap-1.5 text-xs text-neutral-400">
          <input type="checkbox" checked={onlyB} onChange={(e) => setOnlyB(e.target.checked)} className="accent-fuchsia-500" />
          option-B items only
        </label>
        <label className="flex items-center gap-1.5 text-xs text-neutral-400">
          <input type="checkbox" checked={showDecided} onChange={(e) => setShowDecided(e.target.checked)} className="accent-fuchsia-500" />
          include decided
        </label>
      </div>
      <ErrorBox error={error} />

      <div className="grid gap-4 lg:grid-cols-[360px_1fr]">
        <ul className="max-h-[75vh] space-y-1 overflow-auto pr-1">
          {items.map((i) => (
            <li key={i.id}>
              <button onClick={() => setSelected(i.id)}
                className={`w-full rounded-md border px-3 py-2 text-left transition ${
                  selected === i.id ? 'border-fuchsia-700 bg-neutral-900' : 'border-neutral-800 hover:bg-neutral-900/60'}`}>
                <div className="flex items-center gap-2 text-sm">
                  <span className="truncate text-neutral-200">{i.source}</span>
                  {i.decision && <Badge tone="border-emerald-800 text-emerald-300">{i.decision}</Badge>}
                  <span className="ml-auto shrink-0 text-xs text-neutral-500">{i.received_at}</span>
                </div>
                <div className="mt-1 flex flex-wrap items-center gap-1 text-xs text-neutral-500">
                  <span>{i.domain} · {i.entities} things · {i.links} facts{i.invalidations ? ` · ${i.invalidations} changes` : ''}</span>
                  {i.needs_review_b && <Badge tone="border-fuchsia-700 text-fuchsia-300">B</Badge>}
                </div>
                <div className="mt-1"><Flags flags={i.flags} /></div>
              </button>
            </li>
          ))}
          {queue && !items.length && <li className="text-sm text-neutral-500">Nothing waiting.</li>}
        </ul>
        <div>
          {proposal
            ? <ProposalView proposal={proposal} onDecided={decided} />
            : <p className="text-sm text-neutral-500">Pick an item on the left.</p>}
        </div>
      </div>
    </div>
  )
}
