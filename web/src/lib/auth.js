// The access token in token mode (D-037 item 4): kept in this browser until "sign out". In local mode there is
// none. Reads and writes are guarded: storage can be unavailable (private windows, blocked site data).
const KEY = 'kb-token'

export function getToken() {
  try { return localStorage.getItem(KEY) || null } catch { return null }
}

export function setToken(token) {
  try { localStorage.setItem(KEY, token) } catch { /* not kept: asked again next time */ }
}

export function clearToken() {
  try { localStorage.removeItem(KEY) } catch { /* nothing to clear */ }
}
