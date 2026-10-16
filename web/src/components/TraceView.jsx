// The exact path a request took: each backend component queried, what it returned, scores, prompts, timing.
import { useState } from 'react'
import { toast } from 'sonner'
import { ChevronDown, ChevronRight, Copy, Loader2 } from 'lucide-react'
import { cn } from '@/lib/utils'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { ScrollArea } from '@/components/ui/scroll-area'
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
  const [open, setOpen] = useState(false)
  return (
    <div>
      <button onClick={() => setOpen(!open)} className="text-xs text-info hover:underline">
        {open ? 'hide' : 'show'} ({text.length.toLocaleString()} chars)
      </button>
      {open && (
        <ScrollArea className="mt-1 max-h-96 rounded border bg-background">
          <pre className="whitespace-pre-wrap p-3 font-mono text-[11px] leading-relaxed">{text}</pre>
        </ScrollArea>
      )}
    </div>
  )
}

function Rows({ rows }) {
  const cols = [...new Set(rows.flatMap((r) => Object.keys(r)))]
  return (
    <div className="rounded border">
      <Table>
        <TableHeader>
          <TableRow>{cols.map((c) => <TableHead key={c} className="whitespace-nowrap">{c}</TableHead>)}</TableRow>
        </TableHeader>
        <TableBody>
          {rows.slice(0, 60).map((r, i) => (
            <TableRow key={i}>
              {cols.map((c) => (
                <TableCell key={c} className="max-w-[420px] truncate font-mono text-[11px]" title={r[c] == null ? '' : short(r[c])}>
                  {r[c] == null ? <span className="text-muted-foreground">–</span> : short(r[c])}
                </TableCell>
              ))}
            </TableRow>
          ))}
        </TableBody>
      </Table>
      {rows.length > 60 && <div className="px-2 py-1 text-xs text-muted-foreground">…{rows.length - 60} more</div>}
    </div>
  )
}

// Render any JSON value readably: tables for lists of records, collapsible blocks for long text.
function Value({ v }) {
  if (v == null) return <span className="text-muted-foreground">–</span>
  if (typeof v === 'string') return v.length > 240 || v.includes('\n') ? <LongText text={v} /> : <span className="font-mono text-xs">{v}</span>
  if (typeof v !== 'object') return <span className="font-mono text-xs">{String(v)}</span>
  if (Array.isArray(v)) {
    if (!v.length) return <span className="text-muted-foreground">[]</span>
    if (v.every((x) => x && typeof x === 'object' && !Array.isArray(x))) return <Rows rows={v} />
    return <ul className="space-y-0.5">{v.map((x, i) => <li key={i} className="font-mono text-xs">{short(x)}</li>)}</ul>
  }
  return (
    <dl className="grid grid-cols-[max-content_1fr] gap-x-3 gap-y-1.5">
      {Object.entries(v).map(([k, x]) => (
        <div key={k} className="contents">
          <dt className="pt-0.5 font-mono text-[11px] text-muted-foreground">{k}</dt>
          <dd className="min-w-0"><Value v={x} /></dd>
        </div>
      ))}
    </dl>
  )
}

function StepRow({ s, total, open, toggle }) {
  const running = s.status === 'running'
  const left = total ? (s.at_ms / total) * 100 : 0
  const width = total ? Math.max(((s.duration_ms ?? total - s.at_ms) / total) * 100, 0.6) : 0
  return (
    <li className="border-b last:border-0">
      <button onClick={toggle}
        className="grid w-full grid-cols-[24px_1fr_minmax(80px,180px)_64px] items-center gap-2 px-2 py-1.5 text-left hover:bg-muted/40">
        <span className="font-mono text-[11px] text-muted-foreground">{s.n}</span>
        <span className="flex min-w-0 items-center gap-2" style={{ paddingLeft: s.depth * 16 }}>
          {open ? <ChevronDown className="h-3.5 w-3.5 shrink-0" /> : <ChevronRight className="h-3.5 w-3.5 shrink-0" />}
          <ComponentBadge name={s.component} />
          <span className="truncate text-sm">{s.action}</span>
          <span className="truncate text-xs text-muted-foreground">{s.summary}</span>
          {s.status === 'error' && <Badge variant="destructive">error</Badge>}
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
          {s.notes.map((n, i) => <li key={i}>↳ {n}</li>)}
        </ul>
      )}
      {open && (
        <div className="space-y-3 border-t bg-background/60 px-4 py-3" style={{ paddingLeft: 40 + s.depth * 16 }}>
          {s.error && <p className="font-mono text-xs text-destructive">{s.error}</p>}
          {Object.keys(s.inputs || {}).length > 0 && (
            <div><h4 className="mb-1 text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">Inputs</h4><Value v={s.inputs} /></div>
          )}
          <div>
            <h4 className="mb-1 text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">Output</h4>
            {s.output == null ? <span className="text-xs text-muted-foreground">{running ? 'running…' : 'none recorded'}</span> : <Value v={s.output} />}
          </div>
        </div>
      )}
    </li>
  )
}

export default function TraceView({ trace: t }) {
  const [open, setOpen] = useState(() => new Set())
  if (!t) return null
  const steps = t.step_list || []
  const total = t.status === 'running'
    ? Math.max(...steps.map((s) => s.at_ms + (s.duration_ms || 0)), 1)
    : t.duration_ms
  const counts = steps.reduce((m, s) => ({ ...m, [s.component]: (m[s.component] || 0) + 1 }), {})
  const tokens = steps.filter((s) => s.component === 'llm').reduce((n, s) => n + (s.output?.tokens || 0), 0)
  const toggle = (n) => setOpen((o) => { const x = new Set(o); x.has(n) ? x.delete(n) : x.add(n); return x })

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
        <div className="ml-auto flex gap-1">
          <Button variant="ghost" size="sm" onClick={() => setOpen(new Set(steps.map((s) => s.n)))}>Expand all</Button>
          <Button variant="ghost" size="sm" onClick={() => setOpen(new Set())}>Collapse</Button>
          <Button variant="outline" size="sm" onClick={copy}><Copy />JSON</Button>
        </div>
      </div>
      <div className="flex flex-wrap gap-1.5 border-b px-3 py-2">
        {Object.entries(counts).map(([c, n]) => <ComponentBadge key={c} name={c} count={n} />)}
      </div>
      {t.error && <p className="border-b px-3 py-2 font-mono text-xs text-destructive">{t.error}</p>}
      <ul>
        {steps.map((s) => <StepRow key={s.n} s={s} total={total} open={open.has(s.n)} toggle={() => toggle(s.n)} />)}
        {!steps.length && <li className="px-3 py-2 text-xs text-muted-foreground">waiting for the first step…</li>}
      </ul>
    </div>
  )
}
