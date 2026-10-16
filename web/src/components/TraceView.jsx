// The exact path a request took: each backend component that ran, what it is, what it returned, timing.
// "Components used" explains each component in plain words; each step expands in place (shadcn Accordion).
import { useState } from 'react'
import { toast } from 'sonner'
import { Copy, Loader2 } from 'lucide-react'
import { cn } from '@/lib/utils'
import { Accordion, AccordionContent, AccordionItem, AccordionTrigger } from '@/components/ui/accordion'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { ScrollArea } from '@/components/ui/scroll-area'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table'
import { COMPONENTS } from '@/lib/trace-components'

// one colour per component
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

export function ComponentBadge({ name }) {
  return (
    <span className={cn('inline-flex shrink-0 items-center rounded border px-1.5 py-0.5 text-[11px] font-medium', COMPONENT_STYLE[name])}
      title={COMPONENTS[name]?.what}>
      {COMPONENTS[name]?.label || name}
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
        <ScrollArea className="rounded border bg-background" viewportClassName="max-h-[45vh]">
          <pre className="whitespace-pre-wrap p-3 font-mono text-[11px] leading-relaxed">{text}</pre>
        </ScrollArea>
      )}
    </div>
  )
}

// A list of records as a table; scrolls both ways. Short columns (ids, scores) first, long text last.
function Rows({ rows }) {
  const width = (c) => Math.max(...rows.map((r) => (r[c] == null ? 0 : short(r[c]).length)))
  const cols = [...new Set(rows.flatMap((r) => Object.keys(r)))]
    .map((c, i) => ({ c, i, long: width(c) > 60 }))
    .sort((a, b) => a.long - b.long || a.i - b.i)
    .map((x) => x.c)
  return (
    <div className="space-y-1">
      <ScrollArea horizontal className="rounded border" viewportClassName="max-h-[45vh]">
        <Table containerClassName="overflow-visible">
          <TableHeader className="sticky top-0 z-10 bg-card">
            <TableRow>{cols.map((c) => <TableHead key={c} className="whitespace-nowrap">{c}</TableHead>)}</TableRow>
          </TableHeader>
          <TableBody>
            {rows.map((r, i) => (
              <TableRow key={i}>
                {cols.map((c) => (
                  <TableCell key={c} className="max-w-[520px] truncate font-mono text-[11px]" title={r[c] == null ? '' : short(r[c])}>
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
      <ScrollArea className="rounded border" viewportClassName="max-h-[35vh]">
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
    <section className="space-y-1.5">
      <h4 className="text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">{title}</h4>
      {children}
    </section>
  )
}

// Which components ran, what each one is, how often and how long.
function ComponentsUsed({ steps }) {
  const used = {}
  for (const s of steps) {
    const u = (used[s.component] ||= { runs: 0, ms: 0, first: s.n })
    u.runs += 1
    if (s.component !== 'pipeline') u.ms += s.duration_ms || 0
  }
  const rows = Object.entries(used).filter(([c]) => c !== 'pipeline').sort((a, b) => a[1].first - b[1].first)
  return (
    <div className="border-b px-3 py-3">
      <h4 className="mb-2 text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">
        Components used, in the order they first ran
      </h4>
      <ul className="grid gap-2 md:grid-cols-2" data-testid="components-used">
        {rows.map(([c, u]) => (
          <li key={c} className="flex gap-2 rounded-md border bg-background/40 p-2">
            <div className="w-40 shrink-0 space-y-1">
              <ComponentBadge name={c} />
              <div className="text-[11px] text-muted-foreground">
                ran {u.runs}× · {Math.round(u.ms)} ms
              </div>
            </div>
            <p className="text-xs leading-snug text-muted-foreground">{COMPONENTS[c]?.what}</p>
          </li>
        ))}
      </ul>
    </div>
  )
}

function StepTrigger({ s, total }) {
  const running = s.status === 'running'
  const left = total ? (s.at_ms / total) * 100 : 0
  const width = total ? Math.max(((s.duration_ms ?? total - s.at_ms) / total) * 100, 0.6) : 0
  return (
    <div className="grid w-full grid-cols-[24px_minmax(0,1fr)_minmax(60px,160px)_60px] items-center gap-2 pr-2">
      <span className="font-mono text-[11px] text-muted-foreground">{s.n}</span>
      <span className="flex min-w-0 items-center gap-2" style={{ paddingLeft: s.depth * 18 }}>
        <ComponentBadge name={s.component} />
        <span className="truncate font-normal">{s.action}</span>
        <span className="hidden truncate text-xs font-normal text-muted-foreground md:inline">{s.summary}</span>
        {s.status === 'error' && <Badge variant="destructive">error</Badge>}
        {s.notes?.length > 0 && <Badge variant="warning">{s.notes.length} note{s.notes.length > 1 ? 's' : ''}</Badge>}
      </span>
      <span className="relative h-2 rounded bg-muted">
        <span className={cn('absolute top-0 h-2 rounded', BAR_STYLE[s.component], running && 'animate-pulse')}
          style={{ left: `${left}%`, width: `${Math.min(width, 100 - left)}%` }} />
      </span>
      <span className="text-right font-mono text-[11px] font-normal text-muted-foreground">
        {running ? <Loader2 className="ml-auto h-3.5 w-3.5 animate-spin" /> : `${Math.round(s.duration_ms)} ms`}
      </span>
    </div>
  )
}

function StepDetail({ s, steps }) {
  const info = COMPONENTS[s.component]
  const children = steps.filter((x) => x.parent === s.n)
  return (
    <div className="space-y-4 rounded-md border bg-background/50 p-4" style={{ marginLeft: 26 + s.depth * 18 }}>
      <div className="space-y-1 text-xs">
        <p><span className="font-semibold">What this is: </span><span className="text-muted-foreground">{info?.what}</span></p>
        <p><span className="font-semibold">How to read it: </span><span className="text-muted-foreground">{info?.read}</span></p>
        <p><span className="font-semibold">Result: </span><span className="text-muted-foreground">{s.summary || '—'}</span></p>
        {children.length > 0 && (
          <p className="text-muted-foreground">Runs steps {children.map((c) => c.n).join(', ')} beneath it.</p>
        )}
      </div>
      {s.error && <p className="font-mono text-xs text-destructive">{s.error}</p>}
      {s.notes?.length > 0 && (
        <Block title="Notes">
          <ul className="space-y-1 text-xs text-warning">{s.notes.map((x, k) => <li key={k}>↳ {x}</li>)}</ul>
        </Block>
      )}
      {Object.keys(s.inputs || {}).length > 0 && <Block title="Inputs"><Value v={s.inputs} /></Block>}
      {s.component !== 'pipeline' || s.output != null ? (
        <Block title="Output">
          {s.output == null
            ? <span className="text-xs text-muted-foreground">{s.status === 'running' ? 'running…' : 'none recorded'}</span>
            : <Value v={s.output} />}
        </Block>
      ) : null}
    </div>
  )
}

export default function TraceView({ trace: t }) {
  const [open, setOpen] = useState([])
  if (!t) return null
  const steps = t.step_list || []
  const total = t.status === 'running'
    ? Math.max(...steps.map((s) => s.at_ms + (s.duration_ms || 0)), 1)
    : t.duration_ms
  const llmSteps = steps.filter((s) => s.component === 'llm')
  const tokens = llmSteps.reduce((n, s) => n + (s.output?.tokens || 0), 0)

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
          {steps.length} steps · {Math.round(total || 0)} ms · {llmSteps.length} AI call{llmSteps.length === 1 ? '' : 's'} · {tokens.toLocaleString()} tokens
        </span>
        <div className="ml-auto flex gap-1">
          <Button variant="ghost" size="sm" onClick={() => setOpen(steps.map((s) => String(s.n)))}>Expand all</Button>
          <Button variant="ghost" size="sm" onClick={() => setOpen([])}>Collapse all</Button>
          <Button variant="outline" size="sm" onClick={copy}><Copy />JSON</Button>
        </div>
      </div>
      {t.error && <p className="border-b px-3 py-2 font-mono text-xs text-destructive">{t.error}</p>}
      {steps.length > 0 && <ComponentsUsed steps={steps} />}
      <div className="px-3 pt-2">
        <h4 className="text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">
          Steps, in the order they ran — click one to expand
        </h4>
      </div>
      <Accordion type="multiple" value={open} onValueChange={setOpen} className="px-1">
        {steps.map((s) => (
          <AccordionItem key={s.n} value={String(s.n)} className="last:border-0" data-testid={`step-${s.n}`}>
            <AccordionTrigger className="px-2 py-2 hover:bg-muted/40 hover:no-underline">
              <StepTrigger s={s} total={total} />
            </AccordionTrigger>
            <AccordionContent className="px-2 pb-3">
              <StepDetail s={s} steps={steps} />
            </AccordionContent>
          </AccordionItem>
        ))}
      </Accordion>
      {!steps.length && <p className="px-3 py-2 text-xs text-muted-foreground">waiting for the first step…</p>}
    </div>
  )
}
