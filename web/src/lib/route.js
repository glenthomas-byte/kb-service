// Page addresses in the hash (#/entry/<id>, #/answers/<id>, …): every page has a link that can be kept or given
// to the owner's AI, and the server only needs to serve index.html at /.
import { useSyncExternalStore } from 'react'

export function parse(hash = location.hash) {
  const parts = hash.replace(/^#\/?/, '').split('/').filter(Boolean).map(decodeURIComponent)
  return { page: parts[0] || 'homeplus', args: parts.slice(1) }   // Home+ is the start page
}

export function href(page, ...args) {
  return '#/' + [page, ...args.filter((a) => a != null)].map(encodeURIComponent).join('/')
}

export function navigate(page, ...args) {
  location.hash = href(page, ...args)
}

// One address for the whole app: every page reads the same snapshot in the same render, so a page that is being
// left never sees the next page's address (it would load, e.g., an answer with an entry's id).
let current = parse()
const listeners = new Set()
window.addEventListener('hashchange', () => {
  current = parse()
  window.scrollTo(0, 0)
  for (const l of listeners) l()
})
const subscribe = (l) => { listeners.add(l); return () => listeners.delete(l) }

export function useRoute() {
  return useSyncExternalStore(subscribe, () => current)
}
