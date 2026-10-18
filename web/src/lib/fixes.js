// Quick fixes (plan 11.2, D-037 item 2): each button's correction, built without AI — the owner's words written
// from the button, and the operations for `correct`. Stored, checked and undoable like any correction.
import { nice } from '@/lib/format'

const name = (names, id) => names[id] || id
const fact = (l, names) => `${name(names, l.from_id)} ${nice(l.type)} ${name(names, l.to_id)}`
const fix = (text, ...operations) => ({ text, changes: { operations } })

// ---------------------------------------------------------------- a fact
export const neverTrue = (l, names, nodeId) =>
  fix(`${fact(l, names)} was never true`, { op: 'retract_fact', link_id: l.id, node_id: nodeId })

export const ended = (l, names, nodeId, when) =>
  fix(`${fact(l, names)} ended${when ? ` in ${when}` : ''}`, { op: 'end_fact', link_id: l.id, node_id: nodeId, ended: when || null })

export const fixDates = (l, names, nodeId, from, to) =>
  fix(`${fact(l, names)}: ${from ? `from ${from}` : 'start unknown'}${to ? `, until ${to}` : ', still true'}`,
    { op: 'fix_dates', link_id: l.id, node_id: nodeId, valid_from: from || null, valid_to: to || null })

export const confirmFact = (l, names, nodeId) =>
  fix(`Yes, ${fact(l, names)} is right`, { op: 'confirm_claim', link_id: l.id, node_id: nodeId })

// ---------------------------------------------------------------- a detail
export const setDetail = (e, key, value) =>
  fix(`${e.name}'s ${nice(key)} is ${value}`, { op: 'set_detail', node_id: e.id, key, value })

export const removeDetail = (e, key) =>
  fix(`${e.name} has no ${nice(key)}; that detail is wrong`, { op: 'remove_detail', node_id: e.id, key })

export const confirmDetail = (e, key, value) =>
  fix(`Yes, ${e.name}'s ${nice(key)} is ${value}`, { op: 'confirm_claim', node_id: e.id, key })

// ---------------------------------------------------------------- the entry
export const same = (e, other) =>
  fix(`${e.name} and ${other.name} are the same`, { op: 'same', keep: e.id, drop: other.id })

export const notSame = (e, other) =>
  fix(`${e.name} and ${other.name} are different`, { op: 'not_same', a: e.id, b: other.id })

// other: an entry {id, name} or a new one {name, type}; `reversed` puts this entry at the "to" end
export const addFact = (e, type, other, { reversed = false, from, to, attributes } = {}) => {
  const ref = other.id || { name: other.name, type: other.type }
  const [a, b] = reversed ? [ref, e.id] : [e.id, ref]
  const words = reversed ? `${other.name} ${nice(type)} ${e.name}` : `${e.name} ${nice(type)} ${other.name}`
  return fix(`${words}${from ? ` since ${from}` : ''}${to ? ` until ${to}` : ''}`,
    { op: 'add_fact', from: a, type, to: b, attributes: attributes || {}, valid_from: from || null, valid_to: to || null })
}

// ---------------------------------------------------------------- an event
const event = (ev) => `${ev.title || nice(ev.kind)} on ${ev.occurred_on}`

export const eventStatus = (ev, status) =>
  fix({ happened: `${event(ev)} happened`, cancelled: `${event(ev)} was cancelled`, planned: `${event(ev)} is still planned` }[status],
    { op: 'event_status', event_id: ev.id, status })

export const eventDate = (ev, when) =>
  fix(`${ev.title || nice(ev.kind)} was on ${when}, not ${ev.occurred_on}`, { op: 'event_date', event_id: ev.id, occurred_on: when })
