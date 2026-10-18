// Shared building blocks for the pages (built on shadcn/ui).
import { AlertCircle } from 'lucide-react'
import { Alert, AlertDescription } from '@/components/ui/alert'
import { Badge } from '@/components/ui/badge'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Skeleton } from '@/components/ui/skeleton'

// An error from the API: its message, and the hint when the server gave one.
export function ErrorAlert({ error }) {
  if (!error) return null
  const message = typeof error === 'string' ? error : error.message
  return (
    <Alert variant="destructive">
      <AlertCircle className="h-4 w-4" />
      <AlertDescription className="whitespace-pre-wrap text-sm">
        {message}
        {error.hint && <span className="mt-1 block text-xs opacity-80">{error.hint}</span>}
      </AlertDescription>
    </Alert>
  )
}

export function Section({ title, right, children, className }) {
  return (
    <Card className={className}>
      {title && (
        <CardHeader className="flex-row items-center gap-3 space-y-0 border-b px-4 py-2.5">
          <CardTitle className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">{title}</CardTitle>
          <div className="ml-auto">{right}</div>
        </CardHeader>
      )}
      <CardContent className="p-4">{children}</CardContent>
    </Card>
  )
}

export function Loading({ lines = 3 }) {
  return <div className="space-y-2">{Array.from({ length: lines }, (_, i) => <Skeleton key={i} className="h-5 w-full" />)}</div>
}

export function Empty({ children }) {
  return <p className="text-sm text-muted-foreground">{children}</p>
}

const FLAG_VARIANT = {
  merge_candidate: 'warning',
  name_taken: 'warning',
  retraction: 'destructive',
  overrides_owner_fact: 'destructive',
  claim: 'outline',
  reminder: 'accent',
}

export function Flags({ flags = [] }) {
  return (
    <span className="flex flex-wrap gap-1">
      {flags.map((f) => <Badge key={f} variant={FLAG_VARIANT[f] || 'outline'}>{f.replaceAll('_', ' ')}</Badge>)}
    </span>
  )
}

export function Attrs({ attrs }) {
  const items = Object.entries(attrs || {})
  if (!items.length) return null
  return (
    <span className="text-xs text-muted-foreground">
      {items.map(([k, v]) => <span key={k} className="mr-2">{k}: <span className="text-foreground/80">{String(v)}</span></span>)}
    </span>
  )
}
