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

// The user picked in the header (local mode, D-047 item 1): this computer can show any user's memory.
const USER_KEY = 'kb-user'

export function getUser() {
  try { return localStorage.getItem(USER_KEY) || null } catch { return null }
}

export function setUser(user) {
  try { user ? localStorage.setItem(USER_KEY, user) : localStorage.removeItem(USER_KEY) } catch { /* not kept */ }
}
