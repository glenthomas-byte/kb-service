// The exact path a request took: each backend component queried, what it returned, scores, prompts, timing.
// The waterfall lists the steps; clicking one opens its full detail in a dialog (80% of the screen).
import { useEffect, useState } from 'react'
import { toast } from 'sonner'
import { ChevronLeft, ChevronRight, Copy, Loader2, Maximize2 } from 'lucide-react'
import { cn } from '@/lib/utils'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { ScrollArea } from '@/components/ui/scroll-area'
import { Separator } from '@/components/ui/separator'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table'

// one colour per backend component (names match prototype/kbtrace.py COMPONENTS)
const COMPONENT_STYLE = {
  pipeline:        'border-neutral-600 text-neutral-300',
  store:           'border-emerald-700 text-emerald-300 bg-emerald-500/10',
  entity_match:    'border-sky-700 text-sky-300 bg-sky-500/10',
  entity_vectors:  'border-violet-700 text-violet-300 bg-violet-500/10',
  graph:           'border-teal-700 text-teal-300 bg-teal-500/10',
  keyword_index:   'border-amber-700 text-amber-300 bg-amber-500/10',
  passage_vectors: 'border-indigo-700 text-indigo-300 bg-indigo-500/10',
  fusion:          'border-orange-700 text-orange-300 bg-orange-500/10',
  reranker:        'border-pink-700 text-pink-300 bg-pink-500/10',
  llm:             'border-fuchsia-600 text-fuchsia-300 bg-fuchsia-500/10',
}
const BAR_STYLE = {
  pipeline: 'bg-neutral-500', store: 'bg-emerald-500', entity_match: 'bg-sky-500', entity_vectors: 'bg-violet-500',
  graph: 'bg-teal-500', keyword_index: 'bg-amber-500', passage_vectors: 'bg-indigo-500', fusion: 'bg-orange-500',
  reranker: 'bg-pink-500', llm: 'bg-fuchsia-500',
}

export function ComponentBadge({ name, count }) {
  return (
    <span className={cn('inline-flex items-center gap-1 rounded border px-1.5 py-0.5 font-mono text-[11px]', COMPONENT_STYLE[name])}>
      {name}{count != null && <span className="opacity-60">×{count}</span>}
    </span>
  )
}

const short = (v) => (typeof v === 'object' && v !== null ? JSON.stringify(v) : String(v))

function LongText({ text }) {
  const [open, setOpen] = useState(text.length < 2000)
  return (
    <div className="space-y-1">
      <button onClick={() => setOpen(!open)} className="text-xs text-info hover:underline">
        {open ? 'hide' : 'show'} ({text.length.toLocaleString()} chars)
      </button>
      {open && (
        <ScrollArea className="rounded border bg-background" viewportClassName="max-h-[50vh]">
          <pre className="whitespace-pre-wrap p-3 font-mono text-[11px] leading-relaxed">{text}</pre>
        </ScrollArea>
      )}
    </div>
  )
}

// A list of records as a table; scrolls both ways inside the dialog.
function Rows({ rows }) {
  // short columns (ids, scores, ranks) first so they stay visible; long text (snippets, facts) last
  const width = (c) => Math.max(...rows.map((r) => (r[c] == null ? 0 : short(r[c]).length)))
  const cols = [...new Set(rows.flatMap((r) => Object.keys(r)))]
    .map((c, i) => ({ c, i, long: width(c) > 60 }))
    .sort((a, b) => a.long - b.long || a.i - b.i)
    .map((x) => x.c)
  return (
    <div className="space-y-1">
      <ScrollArea horizontal className="rounded border" viewportClassName="max-h-[50vh]">
        <Table containerClassName="overflow-visible">
          <TableHeader className="sticky top-0 z-10 bg-card">
            <TableRow>{cols.map((c) => <TableHead key={c} className="whitespace-nowrap">{c}</TableHead>)}</TableRow>
          </TableHeader>
          <TableBody>
            {rows.map((r, i) => (
              <TableRow key={i}>
                {cols.map((c) => (
                  <TableCell key={c} className="max-w-[560px] truncate font-mono text-[11px]" title={r[c] == null ? '' : short(r[c])}>
                    {r[c] == null ? <span className="text-muted-foreground">–</span> : short(r[c])}
                  </TableCell>
                ))}
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </ScrollArea>
      <div className="text-[11px] text-muted-foreground">{rows.length} row{rows.length === 1 ? '' : 's'}</div>
    </div>
  )
}

// Render any JSON value readably: tables for lists of records, scrollable blocks for long text.
function Value({ v }) {
  if (v == null) return <span className="text-muted-foreground">–</span>
  if (typeof v === 'string') return v.length > 240 || v.includes('\n') ? <LongText text={v} /> : <span className="font-mono text-xs">{v}</span>
  if (typeof v !== 'object') return <span className="font-mono text-xs">{String(v)}</span>
  if (Array.isArray(v)) {
    if (!v.length) return <span className="text-muted-foreground">[]</span>
    if (v.every((x) => x && typeof x === 'object' && !Array.isArray(x))) return <Rows rows={v} />
    return (
      <ScrollArea className="rounded border" viewportClassName="max-h-[40vh]">
        <ul className="space-y-0.5 p-2">{v.map((x, i) => <li key={i} className="font-mono text-xs">{short(x)}</li>)}</ul>
      </ScrollArea>
    )
  }
  return (
    <dl className="grid grid-cols-[max-content_minmax(0,1fr)] gap-x-4 gap-y-2">
      {Object.entries(v).map(([k, x]) => (
        <div key={k} className="contents">
          <dt className="pt-0.5 font-mono text-[11px] text-muted-foreground">{k}</dt>
          <dd className="min-w-0"><Value v={x} /></dd>
        </div>
      ))}
    </dl>
  )
}

function Block({ title, children }) {
  return (
    <section className="space-y-2">
      <h4 className="text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">{title}</h4>
      {children}
    </section>
  )
}

// Full detail of one step, with previous/next to walk the path (also ← / → keys).
function StepDialog({ steps, n, onChange }) {
  const i = steps.findIndex((s) => s.n === n)
  const s = steps[i]
  const go = (d) => { const t = steps[i + d]; if (t) onChange(t.n) }
  useEffect(() => {
    if (n == null) return undefined
    const key = (e) => { if (e.key === 'ArrowLeft') go(-1); if (e.key === 'ArrowRight') go(1) }
    window.addEventListener('keydown', key)
    return () => window.removeEventListener('keydown', key)
  })
  const parent = s?.parent ? steps.find((x) => x.n === s.parent) : null
  return (
    <Dialog open={!!s} onOpenChange={(open) => !open && onChange(null)}>
      <DialogContent className="flex h-[80vh] w-[80vw] max-w-none flex-col gap-0 p-0 sm:max-w-none" data-testid="step-dialog">
        {s && (
          <>
            <DialogHeader className="space-y-2 border-b px-6 py-4 pr-14">
              <DialogTitle className="flex flex-wrap items-center gap-2 text-base">
                <span className="font-mono text-sm text-muted-foreground">step {s.n} of {steps.length}</span>
                <ComponentBadge name={s.component} />
                <span>{s.action}</span>
              </DialogTitle>
              <DialogDescription asChild>
                <div className="flex flex-wrap items-center gap-2 text-xs">
                  <span>{s.summary}</span>
                  <Badge variant={s.status === 'ok' ? 'success' : s.status === 'error' ? 'destructive' : 'warning'}>{s.status}</Badge>
                  <span>{s.duration_ms == null ? 'running' : `${Math.round(s.duration_ms)} ms`} · started at {Math.round(s.at_ms)} ms</span>
                  {parent && (
                    <Button variant="link" className="h-auto p-0 text-xs" onClick={() => onChange(parent.n)}>
                      inside step {parent.n}: {parent.action}
                    </Button>
                  )}
                </div>
              </DialogDescription>
            </DialogHeader>
            <ScrollArea className="min-h-0 flex-1">
              <div className="space-y-6 px-6 py-5">
                {s.error && <p className="font-mono text-xs text-destructive">{s.error}</p>}
                {s.notes?.length > 0 && (
                  <Block title="Notes">
                    <ul className="space-y-1 text-sm text-warning">{s.notes.map((x, k) => <li key={k}>↳ {x}</li>)}</ul>
                  </Block>
                )}
                {Object.keys(s.inputs || {}).length > 0 && <Block title="Inputs"><Value v={s.inputs} /></Block>}
                <Separator />
                <Block title="Output">
                  {s.output == null
                    ? <span className="text-xs text-muted-foreground">{s.status === 'running' ? 'running…' : 'none recorded'}</span>
                    : <Value v={s.output} />}
                </Block>
              </div>
            </ScrollArea>
            <div className="flex items-center gap-2 border-t px-6 py-3">
              <Button variant="outline" size="sm" disabled={i <= 0} onClick={() => go(-1)}><ChevronLeft />Previous</Button>
              <Button variant="outline" size="sm" disabled={i >= steps.length - 1} onClick={() => go(1)}>Next<ChevronRight /></Button>
              <span className="text-xs text-muted-foreground">← / → keys move between steps</span>
            </div>
          </>
        )}
      </DialogContent>
    </Dialog>
  )
}

function StepRow({ s, total, onOpen }) {
  const running = s.status === 'running'
  const left = total ? (s.at_ms / total) * 100 : 0
  const width = total ? Math.max(((s.duration_ms ?? total - s.at_ms) / total) * 100, 0.6) : 0
  return (
    <li className="border-b last:border-0">
      <button onClick={onOpen} title="Open step detail"
        className="group grid w-full grid-cols-[24px_1fr_minmax(80px,180px)_64px] items-center gap-2 px-2 py-1.5 text-left hover:bg-muted/40">
        <span className="font-mono text-[11px] text-muted-foreground">{s.n}</span>
        <span className="flex min-w-0 items-center gap-2" style={{ paddingLeft: s.depth * 16 }}>
          <ComponentBadge name={s.component} />
          <span className="truncate text-sm">{s.action}</span>
          <span className="truncate text-xs text-muted-foreground">{s.summary}</span>
          {s.status === 'error' && <Badge variant="destructive">error</Badge>}
          <Maximize2 className="h-3.5 w-3.5 shrink-0 opacity-0 transition group-hover:opacity-60" />
        </span>
        <span className="relative h-2 rounded bg-muted">
          <span className={cn('absolute top-0 h-2 rounded', BAR_STYLE[s.component], running && 'animate-pulse')}
            style={{ left: `${left}%`, width: `${Math.min(width, 100 - left)}%` }} />
        </span>
        <span className="text-right font-mono text-[11px] text-muted-foreground">
          {running ? <Loader2 className="ml-auto h-3.5 w-3.5 animate-spin" /> : `${Math.round(s.duration_ms)} ms`}
        </span>
      </button>
      {s.notes?.length > 0 && (
        <ul className="pb-1.5 pr-2 text-xs text-warning" style={{ paddingLeft: 40 + s.depth * 16 }}>
          {s.notes.map((x, i) => <li key={i} className="truncate" title={x}>↳ {x}</li>)}
        </ul>
      )}
    </li>
  )
}

export default function TraceView({ trace: t }) {
  const [openStep, setOpenStep] = useState(null)
  if (!t) return null
  const steps = t.step_list || []
  const total = t.status === 'running'
    ? Math.max(...steps.map((s) => s.at_ms + (s.duration_ms || 0)), 1)
    : t.duration_ms
  const counts = steps.reduce((m, s) => ({ ...m, [s.component]: (m[s.component] || 0) + 1 }), {})
  const tokens = steps.filter((s) => s.component === 'llm').reduce((n, s) => n + (s.output?.tokens || 0), 0)

  function copy() {
    navigator.clipboard.writeText(JSON.stringify(t, null, 2))
      .then(() => toast.success(`Copied ${t.id} as JSON`), () => toast.error('Copy failed'))
  }

  return (
    <div className="rounded-xl border bg-card" data-testid="trace">
      <div className="flex flex-wrap items-center gap-2 border-b px-3 py-2">
        <span className="font-mono text-xs">{t.id}</span>
        <Badge>{t.kind}</Badge>
        <Badge variant="info">via {t.channel}</Badge>
        <Badge variant={t.status === 'ok' ? 'success' : t.status === 'error' ? 'destructive' : 'warning'}>
          {t.status === 'running' ? <><Loader2 className="mr-1 h-3 w-3 animate-spin" />running</> : t.status}
        </Badge>
        <span className="text-xs text-muted-foreground">
          {steps.length} steps · {Math.round(total || 0)} ms · {counts.llm || 0} LLM call{counts.llm === 1 ? '' : 's'} · {tokens.toLocaleString()} tokens
        </span>
        <Button variant="outline" size="sm" className="ml-auto" onClick={copy}><Copy />JSON</Button>
      </div>
      <div className="flex flex-wrap items-center gap-1.5 border-b px-3 py-2">
        {Object.entries(counts).map(([c, n]) => <ComponentBadge key={c} name={c} count={n} />)}
        <span className="ml-auto text-[11px] text-muted-foreground">click a step for its full detail</span>
      </div>
      {t.error && <p className="border-b px-3 py-2 font-mono text-xs text-destructive">{t.error}</p>}
      <ul>
        {steps.map((s) => <StepRow key={s.n} s={s} total={total} onOpen={() => setOpenStep(s.n)} />)}
        {!steps.length && <li className="px-3 py-2 text-xs text-muted-foreground">waiting for the first step…</li>}
      </ul>
      <StepDialog steps={steps} n={openStep} onChange={setOpenStep} />
    </div>
  )
}
