// Thin fetch wrapper over the kb-service REST API (/api). Paths are relative: the server serves this app at /,
// and in development vite.config.js proxies /api, /health and /ws to :8765. Live traces use lib/ws.js.
// Errors come back as { error: { code, message, hint } }; they are thrown as ApiError.
import { getToken, getUser } from '@/lib/auth'

export class ApiError extends Error {
  constructor(status, error) {
    super(error?.message || `HTTP ${status}`)
    this.status = status
    this.code = error?.code
    this.hint = error?.hint
  }
}

async function request(path, options = {}) {
  const headers = { 'X-KB-Channel': 'web' }
  if (options.body) headers['Content-Type'] = 'application/json'
  const token = getToken()
  if (token) headers.Authorization = `Bearer ${token}`
  else if (getUser()) headers['X-KB-User'] = getUser()              // local mode: the user picked in the header
  const res = await fetch(path, { ...options, headers: { ...headers, ...options.headers } })
  const text = await res.text()
  let data
  try { data = text ? JSON.parse(text) : null } catch { data = text }
  if (!res.ok) throw new ApiError(res.status, data?.error || { message: typeof data === 'string' ? data : res.statusText })
  return data
}

const qs = (params = {}) => {
  const p = new URLSearchParams()
  for (const [k, v] of Object.entries(params)) {
    if (v === '' || v == null) continue
    for (const x of Array.isArray(v) ? v : [v]) p.append(k, x)
  }
  const s = p.toString()
  return s ? `?${s}` : ''
}
const get = (path, params) => request(path + qs(params))
const post = (path, body) => request(path, { method: 'POST', body: JSON.stringify(body ?? {}) })
const del = (path, params) => request(path + qs(params), { method: 'DELETE' })

// One function per tool the pages use (the operation ids of the REST API).
export const api = {
  health:          ()                 => request('/health'),
  signOut:         ()                 => request('/auth/signout', { method: 'POST' }),
  overview:        ()                 => get('/api/overview'),
  adminUsers:      ()                 => get('/api/admin/users'),
  users:           ()                 => get('/api/users'),
  // the start page: questions asked and how each was searched
  requests:        (params)           => get('/api/requests', params),
  request:         (id)               => get(`/api/requests/${id}`),
  // review
  pending:         (params)           => get('/api/proposals', params),
  sources:         ()                 => get('/api/sources'),
  sourceChange:    (body)             => post('/api/sources', body),
  sync:            (body)             => post('/api/sync', body),
  contexts:        ()                 => get('/api/contexts'),
  contextChange:   (body)             => post('/api/contexts', body),
  proposal:        (id)               => get(`/api/proposals/${id}`),
  confirm:         (id, edits)        => post(`/api/proposals/${id}/confirm`, { edits: edits ?? null }),
  reject:          (id, reason)       => post(`/api/proposals/${id}/reject`, { reason: reason ?? null }),
  undo:            (id)               => post(`/api/proposals/${id}/undo`),
  // never-store rules (D-059): the owner's, on the web
  neverRules:      ()                 => get('/api/never-store'),
  neverAdd:        (rule)             => post('/api/never-store', rule),
  neverChange:     (id, changes)      => post(`/api/never-store/${id}`, changes),
  neverRemove:     (id)               => post(`/api/never-store/${id}/remove`),
  neverTry:        (rule)             => post('/api/never-store/try', rule),
  neverAccept:     (id, changes)      => post(`/api/never-store/suggestions/${id}/accept`, changes ?? {}),
  neverReject:     (id, reason)       => post(`/api/never-store/suggestions/${id}/reject`, { reason: reason ?? null }),
  merge:           (keep_id, drop_id, reason) => post('/api/merge', { keep_id, drop_id, reason }),
  rejectMerge:     (a_id, b_id, reason) => post('/api/reject_merge', { a_id, b_id, reason }),
  claimGroups:     (params)           => get('/api/claims/groups', params),
  decideClaims:    (ids, accept, reason) => post('/api/claims/decide', { ids, accept, reason: reason ?? null }),
  // memory
  find:            (name, params)     => get('/api/find', { name, ...params }),
  listNodes:       (params)           => get('/api/nodes', params),
  node:            (id, params)       => get(`/api/nodes/${id}`, params),
  nodePage:        (id)               => get(`/api/nodes/${id}/page`),
  nodeView:        (id)               => get(`/api/nodes/${id}/view`),
  schema:          ()                 => get('/api/schema'),
  correct:         (body)             => post('/api/correct', body),
  removeEntry:     (id, reason)       => del(`/api/nodes/${id}`, { reason }),
  removeMessage:   (id, reason)       => del(`/api/messages/${id}`, { reason }),
  timeline:        (params)           => get('/api/timeline', params),
  // messages
  searchMessages:  (params)           => get('/api/messages/search', params),
  listMessages:    (params)           => get('/api/messages', params),
  notNoise:        (id, reason)       => post(`/api/messages/${id}/not_noise`, { reason: reason ?? null }),
  source:          (id)               => get(`/api/messages/${id}`),
  ingestStatus:    ()                 => get('/api/ingest/status'),
  capture:         (body)             => post('/api/capture', body),
  // answers and activity
  listAnswers:     (params)           => get('/api/answers', params),
  answer:          (id)               => get(`/api/answers/${id}`),
  traces:          (params)           => get('/api/traces', params),
  trace:           (id)               => get(`/api/traces/${id}`),
  taskSummary:     ()                 => get('/api/tasks/summary'),
  releaseTask:     (id)               => post(`/api/tasks/${id}/release`),
  runConnector:    (name, scope)      => post(`/api/connectors/${name}/run`, { scope }),
  // access (D-057 step 5): connected apps, program keys, invites
  accessMine:      ()                 => get('/api/access/mine'),
  appRevoke:       (id)               => post('/api/access/apps/revoke', { id }),
  appContexts:     (id, contexts)     => post('/api/access/apps/contexts', { id, contexts }),
  keyCreate:       (body)             => post('/api/access/keys/create', body),
  keyRevoke:       (prefix)           => post('/api/access/keys/revoke', { prefix }),
  accounts:        ()                 => get('/api/access/accounts'),
  invite:          (email, role)      => post('/api/access/invite', { email, role }),
  withdraw:        (email)            => post('/api/access/withdraw', { email }),
}
