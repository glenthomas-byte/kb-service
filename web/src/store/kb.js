// App state (zustand): navigation, server data and the actions that change it.
// Components keep only form-field state locally; everything fetched or shared lives here.
import { create } from 'zustand'
import { toast } from 'sonner'
import { api } from '@/lib/api'
import { connect, isOpen, onSocket, request } from '@/lib/ws'

// Fold one trace event into a trace object { ...header, step_list }. Idempotent, so the same event
// arriving twice (own request + live feed) is harmless.
function foldEvent(traces, ev) {
  const t = traces[ev.trace_id] || { id: ev.trace_id, step_list: [] }
  let next = t
  if (ev.type === 'trace_start' || ev.type === 'trace_end') next = { ...t, ...ev.trace }
  else if (ev.type === 'step_start' || ev.type === 'step_end') {
    const steps = t.step_list.filter((s) => s.n !== ev.step.n)
    next = { ...t, step_list: [...steps, ev.step].sort((a, b) => a.n - b.n) }
  } else if (ev.type === 'step_note') {
    next = { ...t, step_list: t.step_list.map((s) => s.n === ev.n && !s.notes.includes(ev.note) ? { ...s, notes: [...s.notes, ev.note] } : s) }
  }
  return { ...traces, [ev.trace_id]: next }
}

// Run an async call with a busy flag and an error slot, both keyed by `key`.
async function run(set, key, fn) {
  set((s) => ({ busy: { ...s.busy, [key]: true }, errors: { ...s.errors, [key]: null } }))
  try {
    return await fn()
  } catch (e) {
    set((s) => ({ errors: { ...s.errors, [key]: e.message } }))
    return undefined
  } finally {
    set((s) => ({ busy: { ...s.busy, [key]: false } }))
  }
}

export const useKb = create((set, get) => ({
  busy: {},
  errors: {},

  // ---------------------------------------------------------------- navigation
  tab: 'ask',
  setTab: (tab) => set({ tab }),
  entityId: null,
  openEntity: (id) => { set({ entityId: id, tab: 'browse' }); get().loadEntity(id) },
  sourceId: null,
  openSource: (id) => { set({ sourceId: id }); get().loadSource(id) },
  closeSource: () => set({ sourceId: null }),

  // ---------------------------------------------------------------- WebSocket + traces
  wsStatus: 'connecting',
  initSocket: () => {
    onSocket({
      status: (wsStatus) => set({ wsStatus }),
      hello: (health) => set({ health, backendDown: false }),
      live: (ev) => get().applyEvent(ev),
    })
    connect()
  },
  traces: {},          // trace id -> { ...header, step_list }
  traceList: null,     // headers, newest first
  traceFor: {},        // 'ask' | 'capture' -> trace id of the latest run
  selectedTraceId: null,
  applyEvent: (ev) => {
    set((s) => ({ traces: foldEvent(s.traces, ev) }))
    if (ev.type === 'trace_start' || ev.type === 'trace_end') {
      set((s) => s.traceList
        ? { traceList: [ev.trace, ...s.traceList.filter((t) => t.id !== ev.trace.id)] }
        : {})
    }
  },
  loadTraces: async () => {
    const traceList = await run(set, 'traces', () => api.traces(40))
    if (traceList) set({ traceList })
  },
  loadTrace: async (id) => {
    const have = get().traces[id]
    if (have && have.status !== 'running' && have.step_list?.length === have.steps) return
    const t = await run(set, 'trace', () => api.trace(id))
    if (t) set((s) => ({ traces: { ...s.traces, [id]: t } }))
  },
  openTrace: (id) => { set({ selectedTraceId: id, tab: 'traces' }); get().loadTrace(id) },
  traceDialogId: null,   // trace shown in the dialog over the current page
  openTraceDialog: (id) => { set({ traceDialogId: id }); get().loadTrace(id) },
  closeTraceDialog: () => set({ traceDialogId: null }),

  // Run ask/capture over the WebSocket (live trace) or REST (trace fetched afterwards).
  // `op` names the trace slot (ask | capture); `wsOp` the WebSocket operation when it differs
  runTraced: async (op, args, rest, wsOp = op) => {
    set((s) => ({ traceFor: { ...s.traceFor, [op]: null } }))
    if (isOpen()) {
      return request(wsOp, args, (ev) => {
        get().applyEvent(ev)
        if (ev.type === 'trace_start') set((s) => ({ traceFor: { ...s.traceFor, [op]: ev.trace_id } }))
      })
    }
    const out = await rest()
    if (out?.trace_id) { set((s) => ({ traceFor: { ...s.traceFor, [op]: out.trace_id } })); get().loadTrace(out.trace_id) }
    return out
  },

  // ---------------------------------------------------------------- health
  health: null,
  backendDown: false,
  refreshHealth: async () => {
    try { set({ health: await api.health(), backendDown: false }) }
    catch { set({ health: null, backendDown: true }) }
  },

  // ---------------------------------------------------------------- ask
  // modes: 'question' (server breaks it down) | 'structured' (your breakdown → answer) | 'retrieve' (material only)
  askMode: 'question',
  searchMessages: true,   // D-016: also search original messages (default on)
  setSearchMessages: (searchMessages) => set({ searchMessages }),
  setAskMode: (askMode) => set({ askMode }),
  planText: '',
  setPlanText: (planText) => set({ planText }),
  editPlan: (plan) => set({ askMode: 'structured', planText: JSON.stringify(plan, null, 2) }),
  querySchema: null,
  loadQuerySchema: async () => {
    if (get().querySchema) return
    const querySchema = await run(set, 'querySchema', () => api.querySchema())
    if (querySchema) set({ querySchema })
  },
  retrieved: null,
  runPlan: async () => {
    let plan
    try { plan = JSON.parse(get().planText) } catch (e) {
      set((s) => ({ errors: { ...s.errors, ask: `Breakdown is not valid JSON: ${e.message}` } }))
      return
    }
    const mode = get().askMode
    const sm = get().searchMessages
    set({ answer: null, retrieved: null })
    if (mode === 'retrieve') {
      const retrieved = await run(set, 'ask', () =>
        get().runTraced('ask', { plan, search_messages: sm }, () => api.retrieve(plan, sm), 'retrieve'))
      if (retrieved) set({ retrieved })
    } else {
      const answer = await run(set, 'ask', () =>
        get().runTraced('ask', { plan, search_messages: sm }, () => api.askStructured(plan, sm), 'ask_structured'))
      if (answer) { set({ answer }); get().loadAnswers() }
    }
  },
  answer: null,
  answers: [],
  loadAnswers: async () => {
    const answers = await run(set, 'answers', () => api.answers(15))
    if (answers) set({ answers })
  },
  ask: async (question, asOf) => {
    set({ answer: null, retrieved: null })
    const answer = await run(set, 'ask', () =>
      get().runTraced('ask', { question, as_of: asOf || null, search_messages: get().searchMessages },
        () => api.ask(question, asOf, get().searchMessages)))
    if (answer) { set({ answer }); get().loadAnswers() }
  },

  // ---------------------------------------------------------------- capture
  captured: null,
  capture: async (text, domain) => {
    set({ captured: null })
    const captured = await run(set, 'capture', () =>
      get().runTraced('capture', { text, domain }, () => api.capture(text, domain)))
    if (captured) { set({ captured }); get().refreshHealth() }
    return !!captured
  },

  // ---------------------------------------------------------------- review
  queue: null,
  onlyB: true,          // D-015: review by exception — show only risky items by default
  showDecided: false,
  setOnlyB: (onlyB) => set({ onlyB }),
  setShowDecided: (showDecided) => { set({ showDecided }); get().loadQueue() },
  loadQueue: async () => {
    const queue = await run(set, 'queue', () => api.review({ limit: 200, include_decided: get().showDecided }))
    if (queue) set({ queue })
  },
  visibleQueue: () => (get().queue?.items || []).filter((i) => !get().onlyB || i.needs_review_b),
  proposalId: null,
  proposal: null,
  selectProposal: async (id) => {
    set({ proposalId: id, proposal: null })
    const proposal = await run(set, 'proposal', () => api.proposal(id))
    if (proposal && get().proposalId === id) set({ proposal })
  },

  // accept | edit | reject — used by Review and Capture
  decide: async (kind, id, { note, drop } = {}) => {
    const call = {
      accept: () => api.accept(id, note),
      edit: () => api.edit(id, { ...drop, note }),
      reject: () => api.reject(id, note),
    }[kind]
    const updated = await run(set, 'decide', call)
    if (!updated) return
    toast.success(`${kind === 'edit' ? 'Accepted with removals' : kind === 'accept' ? 'Accepted' : 'Rejected'} — ${id}`)
    const { captured, proposalId, showDecided } = get()
    if (captured?.proposal?.id === id) set({ captured: { ...captured, proposal: updated } })
    if (proposalId === id) set({ proposal: updated })
    get().refreshHealth()
    if (get().tab === 'review') {
      const before = get().visibleQueue()
      await get().loadQueue()
      // move on to the next undecided item
      const next = before.find((i) => i.id !== id && !i.decision)
      if (next && !showDecided) get().selectProposal(next.id)
    }
  },

  // ---------------------------------------------------------------- duplicates
  duplicates: null,
  loadDuplicates: async () => {
    const duplicates = await run(set, 'duplicates', () => api.duplicates())
    if (duplicates) set({ duplicates })
  },
  merge: async (keep, drop) => {
    const r = await run(set, 'dupAction', () => api.merge(keep.id, drop.id, 'same (web)'))
    if (r) { toast.success(`Merged “${drop.name}” into “${keep.name}”`); get().loadDuplicates(); get().refreshHealth() }
  },
  notDuplicate: async (row) => {
    const r = await run(set, 'dupAction', () => api.notDuplicate(row.id, 'different (web)'))
    if (r) { toast.success(`Marked “${row.a.name}” and “${row.b.name}” as different`); get().loadDuplicates() }
  },

  // ---------------------------------------------------------------- browse
  entityQuery: '',
  entityType: 'all',
  setEntityQuery: (entityQuery) => set({ entityQuery }),
  setEntityType: (entityType) => { set({ entityType }); get().loadEntities() },
  entities: null,
  loadEntities: async () => {
    const { entityQuery: q, entityType } = get()
    const entities = await run(set, 'entities', () =>
      api.entities({ q, type: entityType === 'all' ? '' : entityType, limit: 300 }))
    if (entities) set({ entities })
  },
  entity: null,
  loadEntity: async (id) => {
    set({ entity: null })
    const entity = await run(set, 'entity', () => api.entity(id))
    if (entity && get().entityId === id) set({ entity })
  },

  // ---------------------------------------------------------------- stats
  stats: null,
  loadStats: async () => {
    const stats = await run(set, 'stats', () => api.stats())
    if (stats) set({ stats })
  },

  // ---------------------------------------------------------------- original messages
  sources: {},
  loadSource: async (id) => {
    if (get().sources[id]) return
    const src = await run(set, 'source', () => api.source(id))
    if (src) set((s) => ({ sources: { ...s.sources, [id]: src } }))
  },
}))
