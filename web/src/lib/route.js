// Page addresses in the hash (#/entry/<id>, #/answers/<id>, …): every page has a link that can be kept or given
// to the owner's AI, and the server only needs to serve index.html at /.
import { useEffect, useState } from 'react'

export function parse(hash = location.hash) {
  const parts = hash.replace(/^#\/?/, '').split('/').filter(Boolean).map(decodeURIComponent)
  return { page: parts[0] || 'review', args: parts.slice(1) }
}

export function href(page, ...args) {
  return '#/' + [page, ...args.filter((a) => a != null)].map(encodeURIComponent).join('/')
}

export function navigate(page, ...args) {
  location.hash = href(page, ...args)
}

export function useRoute() {
  const [route, setRoute] = useState(() => parse())
  useEffect(() => {
    const on = () => { setRoute(parse()); window.scrollTo(0, 0) }
    window.addEventListener('hashchange', on)
    return () => window.removeEventListener('hashchange', on)
  }, [])
  return route
}
