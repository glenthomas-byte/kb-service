// Applying a quick fix (plan 11.2): `correct` with the button's words and operations, then a toast with Undo.
import { useState } from 'react'
import { toast } from 'sonner'
import { api } from '@/lib/api'

// Returns apply(fix) → true when memory changed. The toast offers Undo (undo_proposal), except for merges.
export function useFix(nodeId, after) {
  const [busy, setBusy] = useState(false)
  const apply = async ({ text, changes }) => {
    setBusy(true)
    try {
      const r = await api.correct({ text, node_id: nodeId, changes })
      if (r.status === 'ask_owner') toast.warning(r.question || 'This needs a decision first')
      else if (r.status === 'nothing_to_change') toast.info('Nothing to change: memory already says that')
      else {
        const undoable = r.proposal_id && !r.merged?.length
        toast.success(text, {
          description: r.notes?.join(' ') || undefined,
          action: undoable ? { label: 'Undo', onClick: () => undo(r.proposal_id, after) } : undefined,
          duration: 8000,
        })
      }
      after?.()
      return r.status === 'applied'
    } catch (e) {
      toast.error(e.message, { description: e.hint })
      return false
    } finally {
      setBusy(false)
    }
  }
  return [busy, apply]
}

async function undo(proposalId, after) {
  try {
    await api.undo(proposalId)
    toast.success('Undone')
    after?.()
  } catch (e) {
    toast.error(e.message, { description: e.hint })
  }
}
