// App state (zustand): who is signed in, the overview counts in the header, the live connection and its feed.
// Each page keeps its own data (pages/*): it loads what it shows and reloads when something changes.
import { create } from 'zustand'
import { api, ApiError } from '@/lib/api'
import { clearToken, getToken, setToken } from '@/lib/auth'
import { connect, disconnect, onSocket } from '@/lib/ws'

const LIVE_KEEP = 200

export const useKb = create((set, get) => ({
  // ---------------------------------------------------------------- server and sign-in
  health: null,            // { status, version, auth }
  backendDown: false,
  needToken: false,        // token mode and no (valid) token in this browser
  signInError: null,
  user: null,

  init: async () => {
    onSocket({
      status: (wsStatus) => set({ wsStatus }),
      hello: (m) => set({ user: m.user }),
      live: (ev) => get().applyLive(ev),
      refused: (err) => { if (err?.code === 'unauthorized') set({ needToken: true }) },
    })
    try {
      const health = await api.health()
      set({ health, backendDown: false })
      if (health.auth === 'token' && !getToken()) return set({ needToken: true })
    } catch {
      return set({ backendDown: true })
    }
    await get().loadOverview()
    if (!get().needToken) connect()
  },

  signIn: async (token) => {
    setToken(token.trim())
    set({ signInError: null })
    try {
      const overview = await api.overview()
      set({ overview, needToken: false, user: overview.user })
      connect()
    } catch (e) {
      clearToken()
      set({ signInError: e instanceof ApiError && e.status === 401 ? 'That token was not accepted.' : e.message })
    }
  },

  signOut: () => {
    clearToken()
    disconnect()
    set({ needToken: true, overview: null, user: null, live: [] })
  },

  // ---------------------------------------------------------------- header counts
  overview: null,
  overviewError: null,
  loadOverview: async () => {
    try {
      const overview = await api.overview()
      set({ overview, overviewError: null, user: overview.user, backendDown: false })
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) return set({ needToken: true })
      if (e instanceof TypeError) return set({ backendDown: true })        // the server is not answering
      set({ overviewError: e.message })
    }
  },

  // ---------------------------------------------------------------- live feed (every traced request)
  wsStatus: 'connecting',
  live: [],                // newest first: trace events for this user
  changed: 0,              // goes up after any request that may have changed memory; pages reload on it
  applyLive: (ev) => {
    set((s) => ({ live: [ev, ...s.live].slice(0, LIVE_KEEP) }))
    // a finished request that may have changed memory (anything but a GET; tools run over the WebSocket count too)
    if (ev.type === 'trace_end' && (ev.trace?.inputs?.method || 'POST') !== 'GET') {
      clearTimeout(get()._refreshTimer)
      set({ _refreshTimer: setTimeout(() => { get().loadOverview(); set((s) => ({ changed: s.changed + 1 })) }, 400) })
    }
  },
  _refreshTimer: null,
}))
