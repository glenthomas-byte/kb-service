// App state (zustand): navigation, server data and the actions that change it.
// Components keep only form-field state locally; everything fetched or shared lives here.
import { create } from 'zustand'
import { toast } from 'sonner'
import { api } from '@/lib/api'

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

  // ---------------------------------------------------------------- health
  health: null,
  backendDown: false,
  refreshHealth: async () => {
    try { set({ health: await api.health(), backendDown: false }) }
    catch { set({ health: null, backendDown: true }) }
  },

  // ---------------------------------------------------------------- ask
  answer: null,
  answers: [],
  loadAnswers: async () => {
    const answers = await run(set, 'answers', () => api.answers(15))
    if (answers) set({ answers })
  },
  ask: async (question, asOf) => {
    set({ answer: null })
    const answer = await run(set, 'ask', () => api.ask(question, asOf))
    if (answer) { set({ answer }); get().loadAnswers() }
  },

  // ---------------------------------------------------------------- capture
  captured: null,
  capture: async (text, domain) => {
    set({ captured: null })
    const captured = await run(set, 'capture', () => api.capture(text, domain))
    if (captured) { set({ captured }); get().refreshHealth() }
    return !!captured
  },

  // ---------------------------------------------------------------- review
  queue: null,
  onlyB: false,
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
