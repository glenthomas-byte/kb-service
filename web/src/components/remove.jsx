// Removing an entry or a message (plan 13.2, D-038 item 2): a confirmation with an optional reason, then a toast
// with Undo (undo_proposal, for 14 days). Opening something removed offers Undo too.
import { useState } from 'react'
import { toast } from 'sonner'
import { Trash2, Undo2 } from 'lucide-react'
import { api } from '@/lib/api'
import { navigate } from '@/lib/route'
import { Button } from '@/components/ui/button'
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { ErrorAlert } from '@/components/kb'

const WHAT = {
  entry: { call: 'removeEntry', back: 'memory', page: 'entry',
    says: 'It leaves every search and answer at once, and its facts are withdrawn. Two entries that are the same thing are merged instead (Same as…).' },
  message: { call: 'removeMessage', back: 'messages', page: 'message',
    says: 'Its text leaves every search; facts and events only it supported are withdrawn; it will not be imported again.' },
}

async function undo(proposalId, what, id) {
  try {
    await api.undo(proposalId)
    toast.success('Brought back')
    navigate(WHAT[what].page, id)
  } catch (e) {
    toast.error(e.message, { description: e.hint })
  }
}

export function RemoveButton({ what, id, name }) {
  const [open, setOpen] = useState(false)
  const [reason, setReason] = useState('')
  const [busy, setBusy] = useState(false)
  const w = WHAT[what]
  const go = async (e) => {
    e.preventDefault()
    setBusy(true)
    try {
      const r = await api[w.call](id, reason.trim() || null)
      setOpen(false)
      toast.success(`Removed ${name}`, { description: `You can undo it until ${r.undo_until}.`, duration: 10000,
        action: { label: 'Undo', onClick: () => undo(r.proposal_id, what, id) } })
      navigate(w.back)
    } catch (err) {
      toast.error(err.message, { description: err.hint })
    } finally {
      setBusy(false)
    }
  }
  return (
    <>
      <Button size="sm" variant="ghost" className="text-destructive hover:text-destructive" onClick={() => setOpen(true)}
        data-testid="remove">
        <Trash2 className="h-4 w-4" /> Remove…
      </Button>
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent className="max-w-lg">
          <form onSubmit={go} className="space-y-4">
            <DialogHeader>
              <DialogTitle>Remove {name}?</DialogTitle>
              <DialogDescription>{w.says} You can undo it for 14 days.</DialogDescription>
            </DialogHeader>
            <Input value={reason} onChange={(e) => setReason(e.target.value)} placeholder="why (optional)" autoFocus />
            <DialogFooter>
              <Button type="button" variant="ghost" onClick={() => setOpen(false)}>Cancel</Button>
              <Button type="submit" variant="destructive" disabled={busy} data-testid="remove-confirm">Remove</Button>
            </DialogFooter>
          </form>
        </DialogContent>
      </Dialog>
    </>
  )
}

// The error for something removed carries "undo_proposal <id>" in its hint: offer the undo right there.
export function RemovedOrError({ error, what, id }) {
  const pid = /undo_proposal (\S+)/.exec(error?.hint || '')?.[1]
  if (!pid) return <ErrorAlert error={error} />
  return (
    <div className="mx-auto max-w-xl space-y-3">
      <ErrorAlert error={{ message: error.message }} />
      <Button onClick={() => undo(pid, what, id)} data-testid="undo-removal"><Undo2 className="h-4 w-4" /> Bring it back</Button>
    </div>
  )
}
