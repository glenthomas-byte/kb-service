// The path a request took, shown over the current page (80% of the screen). Clicking a step inside
// opens that step's detail dialog on top.
import { useKb } from '@/store/kb'
import { Button } from '@/components/ui/button'
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { ScrollArea } from '@/components/ui/scroll-area'
import { ErrorAlert, Loading } from '@/components/kb'
import TraceView from '@/components/TraceView'

export default function TraceDialog() {
  const id = useKb((s) => s.traceDialogId)
  const trace = useKb((s) => (id ? s.traces[id] : null))
  const error = useKb((s) => s.errors.trace)
  const close = useKb((s) => s.closeTraceDialog)
  const openTrace = useKb((s) => s.openTrace)
  const title = trace?.inputs?.question || trace?.inputs?.text || 'Path taken'
  return (
    <Dialog open={!!id} onOpenChange={(open) => !open && close()}>
      <DialogContent className="flex h-[80vh] w-[80vw] max-w-none flex-col gap-0 p-0 sm:max-w-none" data-testid="trace-dialog">
        <DialogHeader className="space-y-1 border-b px-6 py-4 pr-14">
          <DialogTitle className="truncate text-base">Path taken — {title}</DialogTitle>
          <DialogDescription className="flex items-center gap-3 text-xs">
            <span>Every backend component this request touched, what each one is, and what it returned. Expand a step for detail.</span>
            <Button variant="link" className="h-auto p-0 text-xs" onClick={() => { close(); openTrace(id) }}>
              open in Traces tab
            </Button>
          </DialogDescription>
        </DialogHeader>
        <ScrollArea className="min-h-0 flex-1">
          <div className="p-6">
            {trace ? <TraceView trace={trace} /> : error ? <ErrorAlert error={error} /> : <Loading lines={10} />}
          </div>
        </ScrollArea>
      </DialogContent>
    </Dialog>
  )
}
