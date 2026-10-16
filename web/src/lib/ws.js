// WebSocket client for /ws: runs ask/capture with live trace events, and a live feed of
// every traced request (REST, MCP or web). Reconnects automatically.
let socket = null
let seq = 0
let retryMs = 1000
const pending = new Map()      // request id -> { resolve, reject, onEvent }
const handlers = { status: () => {}, live: () => {}, hello: () => {} }

export function onSocket(next) { Object.assign(handlers, next) }

export function connect() {
  if (socket && socket.readyState <= 1) return
  const url = `${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/ws`
  socket = new WebSocket(url)
  handlers.status('connecting')
  socket.onopen = () => {
    retryMs = 1000
    handlers.status('open')
    socket.send(JSON.stringify({ op: 'subscribe' }))
  }
  socket.onmessage = (msg) => {
    const m = JSON.parse(msg.data)
    if (m.type === 'hello') return handlers.hello(m.health)
    if (m.type === 'live') return handlers.live(m.event)
    const req = pending.get(m.id)
    if (!req) return
    if (m.type === 'event') req.onEvent?.(m.event)
    else {
      pending.delete(m.id)
      if (m.type === 'result') req.resolve(m.data)
      else req.reject(new Error(typeof m.detail === 'string' ? m.detail : JSON.stringify(m.detail)))
    }
  }
  socket.onclose = () => {
    handlers.status('closed')
    for (const req of pending.values()) req.reject(new Error('WebSocket closed during the request'))
    pending.clear()
    setTimeout(connect, retryMs)
    retryMs = Math.min(retryMs * 2, 15000)
  }
}

export const isOpen = () => socket?.readyState === WebSocket.OPEN

// Send an op; onEvent receives each trace event while it runs. Resolves with the result.
export function request(op, args, onEvent) {
  return new Promise((resolve, reject) => {
    if (!isOpen()) return reject(new Error('WebSocket not connected'))
    const id = `r${++seq}`
    pending.set(id, { resolve, reject, onEvent })
    socket.send(JSON.stringify({ id, op, args }))
  })
}
