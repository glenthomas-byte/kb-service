import { useEffect } from 'react'
import { useKb } from '@/store/kb'
import { Button } from '@/components/ui/button'
import { Card, CardContent } from '@/components/ui/card'
import { EntityLink, ErrorAlert, Loading, Section } from '@/components/kb'

function Side({ e }) {
  return (
    <Card className="flex-1">
      <CardContent className="p-3">
        <div className="flex items-center gap-2"><EntityLink id={e.id} name={e.name} /> <span className="text-xs text-muted-foreground">{e.type}</span></div>
        <div className="text-xs text-muted-foreground">{e.id} · {e.links} facts{e.aliases.length ? ` · aka ${e.aliases.join(', ')}` : ''}</div>
      </CardContent>
    </Card>
  )
}

export default function DuplicatesPage() {
  const { duplicates, loadDuplicates, merge, notDuplicate } = useKb()
  const busy = useKb((s) => s.busy.dupAction)
  const error = useKb((s) => s.errors.duplicates || s.errors.dupAction)
  useEffect(() => { loadDuplicates() }, [loadDuplicates])

  return (
    <div className="space-y-4">
      <h2 className="text-lg font-semibold">Possible duplicates</h2>
      <p className="text-sm text-muted-foreground">
        Things the system thinks may be the same (e.g. a nickname and a full name). It never merges these on its own.
      </p>
      <ErrorAlert error={error} />
      {!duplicates && <Loading />}
      {duplicates && !duplicates.length && <p className="text-sm text-muted-foreground">No suspected duplicates.</p>}
      {duplicates?.map((x) => (
        <Section key={x.id} title={x.reason}>
          <div className="flex flex-col gap-3 md:flex-row"><Side e={x.a} /><Side e={x.b} /></div>
          <div className="mt-3 flex flex-wrap gap-2">
            <Button variant="success" disabled={busy} onClick={() => merge(x.a, x.b)}>Same — keep “{x.a.name}”</Button>
            <Button variant="success" disabled={busy} onClick={() => merge(x.b, x.a)}>Same — keep “{x.b.name}”</Button>
            <Button variant="outline" disabled={busy} onClick={() => notDuplicate(x)}>Different</Button>
          </div>
        </Section>
      ))}
    </div>
  )
}
