// One message (plan 11.1): the text as it came in, who and what it involves, how it was sorted, and the facts
// taken from it (its extractions, `get_proposal`). Address: #/message/<id>.
import { useEffect, useState } from 'react'
import { api } from '@/lib/api'
import { day, nice } from '@/lib/format'
import { href, useRoute } from '@/lib/route'
import { Badge } from '@/components/ui/badge'
import { Attrs, Empty, Loading, MessageText, Section } from '@/components/kb'
import { RemoveButton, RemovedOrError } from '@/components/remove'

// One extraction: its facts, with refs turned into names (its entities carry the names, new and known).
function Taken({ id }) {
  const [data, setData] = useState(null)
  useEffect(() => { api.proposal(id).then(setData, () => setData(false)) }, [id])
  if (data === null) return <Loading lines={2} />
  if (!data) return null
  const p = data.proposal
  const ids = p.outcome?.ref_ids || {}
  const nameOf = Object.fromEntries(p.entities.flatMap((e) => [[e.ref, e.name], [ids[e.ref], e.name]]))
  const ref = (r) => {
    const id = ids[r] || (r.length > 20 ? r : null)            // a new entry's ref ("n1") or a known entry's id
    return id ? <a href={href('entry', id)} className="text-info hover:underline">{nameOf[r] || r}</a> : <span>{nameOf[r] || r}</span>
  }
  return (
    <div className="space-y-1.5">
      <div className="flex flex-wrap gap-2 text-xs text-muted-foreground">
        <Badge variant="outline">{p.status.replaceAll('_', ' ')}</Badge>
        <span>{day(p.created_at)}{p.model && ` · ${p.model}`}</span>
      </div>
      <ul className="space-y-1 text-sm">
        {p.links.map((l, i) => (
          <li key={i}>
            {ref(l.from_ref)} <span className="text-muted-foreground">{nice(l.type)}</span> {ref(l.to_ref)}
            {Object.keys(l.attributes || {}).length > 0 && <> <Attrs attrs={l.attributes} /></>}
            {(l.valid_from || l.valid_to) && <span className="ml-1 text-xs text-muted-foreground">· {[l.valid_from, l.valid_to].filter(Boolean).join(' – ')}</span>}
            {l.claim && <Badge variant="warning" className="ml-1.5">unconfirmed</Badge>}
            {l.hold && <Badge variant="accent" className="ml-1.5">waits: {nice(l.hold)}</Badge>}
            <span className="block text-xs text-muted-foreground">“{l.evidence}”</span>
          </li>
        ))}
        {p.invalidations.map((inv, i) => (
          <li key={`i${i}`} className="text-sm">{inv.action === 'retract' ? 'withdrew' : 'ended'} a fact <span className="text-xs text-muted-foreground">— “{inv.reason}”</span></li>
        ))}
        {!p.links.length && !p.invalidations.length && <li className="text-muted-foreground">no facts</li>}
      </ul>
    </div>
  )
}

export default function MessagePage() {
  const [id] = useRoute().args
  const [s, setS] = useState(null)
  const [error, setError] = useState(null)
  useEffect(() => {
    let live = true
    setS(null); setError(null)
    api.source(id).then((r) => live && setS(r), (e) => live && setError(e))
    return () => { live = false }
  }, [id])
  if (error) return <RemovedOrError error={error} what="message" id={id} />
  if (!s) return <Loading lines={8} />
  const cls = s.classification
  return (
    <div className="mx-auto grid max-w-6xl grid-cols-1 gap-4 lg:grid-cols-[1fr_340px] [&>*]:min-w-0">
      <Section title={`${s.channel} · ${day(s.received_at)}`} right={
        <span className="flex gap-1">
          {s.noise && <Badge variant="outline">noise</Badge>}
          {s.secrets_removed?.length > 0 && <Badge variant="outline" data-testid="secrets-removed"
            title={`Removed before saving: ${[...new Set(s.secrets_removed)].join(', ')}. The originals were never stored.`}>
            secrets removed: {s.secrets_removed.length}</Badge>}
          {s.disputed && <Badge variant="destructive" title="The owner said part of it was wrong">disputed</Badge>}
          <Badge variant="outline">{s.tier === 'archive' ? 'done' : s.tier === 'staged' ? 'sorted' : 'new'}</Badge>
          <RemoveButton what="message" id={s.id} name="this message" />
        </span>}>
        {s.author && <p className="mb-2 text-xs text-muted-foreground">from {s.author.name || s.author.email || s.author.handle}</p>}
        <MessageText text={s.text} />
        {s.thread?.length > 0 && <p className="mt-3 text-xs text-muted-foreground">Part of a thread of {s.thread.length + 1} messages.</p>}
      </Section>
      <div className="space-y-4">
        <Section title="Involves">
          {s.mentions.length ? (
            <ul className="space-y-0.5 text-sm">
              {s.mentions.map((m) => (
                <li key={m.entity_id}><a href={href('entry', m.entity_id)} className="text-info hover:underline">{m.name || m.entity_id}</a>
                  <span className="ml-1.5 text-xs text-muted-foreground">{nice(m.type)} · {m.how}</span></li>
              ))}
            </ul>
          ) : <Empty>Nothing known yet.</Empty>}
        </Section>
        {cls && (
          <Section title="Sorted as">
            <p className="text-sm">{cls.relevant ? `${nice(cls.kind)} · ${cls.domain || ''}` : 'not worth keeping'}</p>
            {cls.reason && <p className="text-xs text-muted-foreground">{cls.reason}</p>}
          </Section>
        )}
        <Section title="Taken from it">
          {s.extraction_ids.length ? <div className="space-y-3">{s.extraction_ids.map((x) => <Taken key={x} id={x} />)}</div>
            : <Empty>{s.tier === 'archive' ? 'No facts.' : 'Not read for facts yet: waits for your AI.'}</Empty>}
        </Section>
      </div>
    </div>
  )
}
