// Small text helpers shared by the pages.
export const nice = (s) => String(s ?? '').replaceAll('_', ' ')
export const day = (iso) => (iso ? String(iso).slice(0, 10) : '')

// When a fact held: "2024-01 – 2026-06", "since 2026-07", "ended by 2026-08-22".
export function factDates(l) {
  if (l.valid_from && l.valid_to) return `${l.valid_from} – ${l.valid_to}`
  if (l.valid_to) return `until ${l.valid_to}`
  if (l.ended_by) return `${l.valid_from ? `${l.valid_from}, ` : ''}ended by ${l.ended_by}`
  if (l.valid_from) return `since ${l.valid_from}`
  return ''
}
