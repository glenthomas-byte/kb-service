// Thin fetch wrapper over the kb-proto FastAPI backend. Paths are relative;
// vite.config.js proxies /api, /health and /ws to :8765 in dev. Live traces use lib/ws.js.
async function request(path, options = {}) {
  const headers = {}
  if (options.body) headers['Content-Type'] = 'application/json'
  const res = await fetch(path, { ...options, headers: { ...headers, ...options.headers } })
  const text = await res.text()
  let data
  try { data = text ? JSON.parse(text) : null } catch { data = text }
  if (!res.ok) {
    const detail = data?.detail ?? data ?? res.statusText
    throw new Error(typeof detail === 'string' ? detail : JSON.stringify(detail))
  }
  return data
}

const qs = (params) =>
  '?' + new URLSearchParams(
    Object.entries(params).filter(([, v]) => v !== '' && v != null)
  ).toString()

const post = (path, body) => request(path, { method: 'POST', body: JSON.stringify(body ?? {}) })
// REST calls from the page are tagged so traces show where a request came from
const WEB = { 'X-KB-Channel': 'web-rest' }

export const api = {
  health:       ()                    => request('/health'),
  stats:        ()                    => request('/api/stats'),
  capture:      (text, domain)        => request('/api/capture', { method: 'POST', headers: WEB, body: JSON.stringify({ text, domain }) }),
  review:       (params)              => request('/api/review' + qs(params)),
  proposal:     (id)                  => request(`/api/proposals/${id}`),
  accept:       (id, note)            => post(`/api/proposals/${id}/accept`, { note }),
  edit:         (id, body)            => post(`/api/proposals/${id}/edit`, body),
  reject:       (id, note)            => post(`/api/proposals/${id}/reject`, { note }),
  duplicates:   ()                    => request('/api/duplicates'),
  merge:        (keep_id, drop_id, reason) => post('/api/merge', { keep_id, drop_id, reason }),
  notDuplicate: (id, note)            => post(`/api/duplicates/${id}/dismiss`, { note }),
  entities:     (params)              => request('/api/entities' + qs(params)),
  entity:       (key)                 => request(`/api/entities/${encodeURIComponent(key)}`),
  ask:          (question, as_of, search_messages = true) => request('/api/ask', { method: 'POST', headers: WEB, body: JSON.stringify({ question, as_of: as_of || null, search_messages }) }),
  answers:      (limit = 20)          => request('/api/answers' + qs({ limit })),
  source:       (id)                  => request(`/api/sources/${id}`),
  traces:       (limit = 40)          => request('/api/traces' + qs({ limit })),
  querySchema:  ()                    => request('/api/query_schema'),
  askStructured: (plan, search_messages = true) => request('/api/ask_structured', { method: 'POST', headers: WEB, body: JSON.stringify({ plan, search_messages }) }),
  retrieve:     (plan, search_messages = true) => request('/api/retrieve', { method: 'POST', headers: WEB, body: JSON.stringify({ plan, search_messages }) }),
  trace:        (id)                  => request(`/api/traces/${id}`),
}
