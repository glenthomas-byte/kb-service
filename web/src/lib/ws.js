// WebSocket client for /ws: runs any tool with live trace events, and a live feed of every traced request
// (REST, MCP or web) for this user. Reconnects automatically. In token mode the token goes in ?token=; in local
// mode the user picked in the header in ?user=.
import { getToken, getUser } from '@/lib/auth'

let socket = null
let seq = 0
let retryMs = 1000
let stopped = false
const pending = new Map()      // request id -> { resolve, reject, onEvent }
const handlers = { status: () => {}, live: () => {}, hello: () => {}, refused: () => {} }

export function onSocket(next) { Object.assign(handlers, next) }

export function connect() {
  if (socket && socket.readyState <= 1) return
  stopped = false
  const token = getToken()
  const url = `${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/ws` +
    (token ? `?token=${encodeURIComponent(token)}` : getUser() ? `?user=${encodeURIComponent(getUser())}` : '')
  socket = new WebSocket(url)
  handlers.status('connecting')
  socket.onopen = () => {
    retryMs = 1000
    handlers.status('open')
    socket.send(JSON.stringify({ op: 'subscribe' }))
  }
  socket.onmessage = (msg) => {
    const m = JSON.parse(msg.data)
    if (m.type === 'hello') return handlers.hello(m)
    if (m.type === 'live') return handlers.live(m.event)
    if (m.type === 'pong') return
    const req = pending.get(m.id)
    if (!req) {
      if (m.type === 'error') handlers.refused(m.error)        // refused before any request (e.g. no token)
      return
    }
    if (m.type === 'event') req.onEvent?.(m.event)
    else {
      pending.delete(m.id)
      if (m.type === 'result') req.resolve(m.data)
      else req.reject(new Error(m.error?.message || 'request failed'))
    }
  }
  socket.onclose = (e) => {
    handlers.status('closed')
    for (const req of pending.values()) req.reject(new Error('WebSocket closed during the request'))
    pending.clear()
    if (stopped || e.code === 4401 || e.code === 4403) return  // refused: wait for sign-in, do not hammer
    setTimeout(connect, retryMs)
    retryMs = Math.min(retryMs * 2, 15000)
  }
}

export function disconnect() {
  stopped = true
  socket?.close()
  socket = null
}

export const isOpen = () => socket?.readyState === WebSocket.OPEN

// Run a tool by name; onEvent receives each trace event while it runs. Resolves with the result.
export function request(op, args, onEvent) {
  return new Promise((resolve, reject) => {
    if (!isOpen()) return reject(new Error('WebSocket not connected'))
    const id = `r${++seq}`
    pending.set(id, { resolve, reject, onEvent })
    socket.send(JSON.stringify({ id, op, args }))
  })
}
