import { Fragment, useEffect } from 'react'
import { useKb } from '@/store/kb'
import { cn } from '@/lib/utils'
import { Badge } from '@/components/ui/badge'
import { Input } from '@/components/ui/input'
import { ScrollArea } from '@/components/ui/scroll-area'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { Attrs, EntityLink, ErrorAlert, Loading, Section, SourceLink } from '@/components/kb'

const TYPES = ['all', 'person', 'organization', 'place', 'event', 'group', 'document', 'table', 'column',
               'metric', 'business_rule', 'process', 'step', 'unclassified']

function LinkState({ l }) {
  if (l.status === 'retracted') return <Badge variant="destructive">never true</Badge>
  if (l.valid_to) return <Badge>ended</Badge>
  return null
}

function EntityDetail() {
  const d = useKb((s) => s.entity)
  const error = useKb((s) => s.errors.entity)
  if (error) return <ErrorAlert error={error} />
  if (!d) return <Loading lines={8} />
  const e = d.entity
  return (
    <div className="space-y-4">
      <div>
        <h3 className="text-xl font-semibold" data-testid="entity-name">{e.name}</h3>
        <div className="text-xs text-muted-foreground">{e.type} · {e.id}{e.aliases.length ? ` · aka ${e.aliases.join(', ')}` : ''}</div>
      </div>
      {Object.keys(e.attributes).length > 0 && (
        <Section title="Attributes">
          <dl className="grid grid-cols-[max-content_1fr] gap-x-4 gap-y-1 text-sm">
            {Object.entries(e.attributes).map(([k, v]) => (
              <Fragment key={k}><dt className="text-muted-foreground">{k}</dt><dd>{String(v)}</dd></Fragment>
            ))}
          </dl>
        </Section>
      )}
      <Section title={`Facts (${d.links.length})`}>
        {!d.links.length && <p className="text-sm text-muted-foreground">None.</p>}
        <ul className="space-y-2">
          {d.links.map((l) => (
            <li key={l.id} className={cn('text-sm', (l.status === 'retracted' || l.valid_to) && 'opacity-60')}>
              <div className="flex flex-wrap items-center gap-2">
                {l.direction === 'out'
                  ? <><span className="text-muted-foreground">{e.name}</span> <span className="font-mono text-primary">{l.type}</span> → <EntityLink id={l.other.id} name={l.other.name} /></>
                  : <><EntityLink id={l.other.id} name={l.other.name} /> <span className="font-mono text-primary">{l.type}</span> → <span className="text-muted-foreground">{e.name}</span></>}
                <LinkState l={l} />
              </div>
              <div className="flex flex-wrap items-center gap-3 text-xs text-muted-foreground">
                <span>{l.valid_from || '?'} → {l.valid_to || 'present'}</span>
                <Attrs attrs={l.attributes} />
                <SourceLink id={l.source_id} />
              </div>
            </li>
          ))}
        </ul>
      </Section>
      {d.encounters.length > 0 && (
        <Section title={`Encounters (${d.encounters.length})`}>
          <ul className="space-y-1 text-sm">
            {d.encounters.map((ev) => (
              <li key={ev.id}>{ev.occurred_on}: {ev.people.join(', ')}
                {ev.context_name && <span className="text-muted-foreground"> @ {ev.context_name}</span>} <SourceLink id={ev.source_id} /></li>
            ))}
          </ul>
        </Section>
      )}
      {d.suspected_duplicates.length > 0 && <p className="text-sm text-warning">Possible duplicate — see the Duplicates tab.</p>}
    </div>
  )
}

export default function BrowsePage() {
  const { entityQuery, entityType, setEntityQuery, setEntityType, entities, loadEntities, entityId, openEntity } = useKb()
  const error = useKb((s) => s.errors.entities)

  // reload the list shortly after typing stops
  useEffect(() => {
    const t = setTimeout(loadEntities, 200)
    return () => clearTimeout(t)
  }, [entityQuery, loadEntities])

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-2">
        <h2 className="mr-2 text-lg font-semibold">Browse</h2>
        <Input value={entityQuery} onChange={(e) => setEntityQuery(e.target.value)} placeholder="Filter by name or alias" className="w-64" />
        <Select value={entityType} onValueChange={setEntityType}>
          <SelectTrigger className="w-44"><SelectValue /></SelectTrigger>
          <SelectContent>
            {TYPES.map((t) => <SelectItem key={t} value={t}>{t === 'all' ? 'all types' : t}</SelectItem>)}
          </SelectContent>
        </Select>
        {entities && <span className="text-xs text-muted-foreground">{entities.total} things</span>}
      </div>
      <ErrorAlert error={error} />
      <div className="grid gap-4 lg:grid-cols-[340px_1fr]">
        <ScrollArea className="h-[75vh] pr-2">
          <ul className="space-y-0.5" data-testid="entity-list">
            {entities?.items.map((e) => (
              <li key={e.id}>
                <button onClick={() => openEntity(e.id)}
                  className={cn('flex w-full items-center gap-2 rounded px-2 py-1.5 text-left text-sm transition',
                    entityId === e.id ? 'bg-accent' : 'hover:bg-card')}>
                  <span className="truncate">{e.name}</span>
                  <span className="ml-auto shrink-0 text-xs text-muted-foreground">{e.type} · {e.links}</span>
                </button>
              </li>
            ))}
            {!entities && <Loading lines={10} />}
          </ul>
        </ScrollArea>
        <div>{entityId ? <EntityDetail /> : <p className="text-sm text-muted-foreground">Pick something on the left.</p>}</div>
      </div>
    </div>
  )
}
