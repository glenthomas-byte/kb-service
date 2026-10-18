// Quick-fix pieces (plan 11.2): a small form dialog for fixes that need a date or a value, and a picker for
// another entry. Applying a fix is lib/useFix.js.
import { useEffect, useState } from 'react'
import { api } from '@/lib/api'
import { nice } from '@/lib/format'
import { Button } from '@/components/ui/button'
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'

// A dialog with a few fields; onSubmit(values) returns true to close.
export function FixDialog({ open, onOpenChange, title, description, fields, submitLabel = 'Save', onSubmit, busy, children }) {
  const [values, setValues] = useState({})
  useEffect(() => {
    if (open) setValues(Object.fromEntries(fields.map((f) => [f.key, f.initial ?? ''])))
  }, [open]) // eslint-disable-line react-hooks/exhaustive-deps -- reset only when it opens
  const submit = async (e) => {
    e.preventDefault()
    if (await onSubmit(values)) onOpenChange(false)
  }
  const missing = fields.some((f) => f.required && !String(values[f.key] ?? '').trim())
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-lg">
        <form onSubmit={submit} className="space-y-4">
          <DialogHeader>
            <DialogTitle>{title}</DialogTitle>
            {description && <DialogDescription>{description}</DialogDescription>}
          </DialogHeader>
          {fields.map((f) => (
            <div key={f.key} className="space-y-1.5">
              <Label htmlFor={`fix-${f.key}`}>{f.label}</Label>
              <Input id={`fix-${f.key}`} value={values[f.key] ?? ''} placeholder={f.placeholder}
                onChange={(e) => setValues({ ...values, [f.key]: e.target.value })} data-testid={`fix-${f.key}`} />
              {f.help && <p className="text-xs text-muted-foreground">{f.help}</p>}
            </div>
          ))}
          {children?.(values, setValues)}
          <DialogFooter>
            <Button type="button" variant="ghost" onClick={() => onOpenChange(false)}>Cancel</Button>
            <Button type="submit" disabled={busy || missing} data-testid="fix-submit">{submitLabel}</Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}

// Search for another entry by name, nickname or meaning; pick one.
export function EntryPicker({ exclude, types, onPick, picked }) {
  const [q, setQ] = useState('')
  const [hits, setHits] = useState([])
  const only = types?.join(',') || ''        // a string, so a new array each render does not search again
  useEffect(() => {
    if (q.trim().length < 2) return setHits([])
    let live = true
    const t = setTimeout(() => api.find(q.trim(), { limit: 8 })
      .then((r) => live && setHits(r.matches.filter((m) => m.id !== exclude && (!only || only.split(',').includes(m.type)))))
      .catch(() => live && setHits([])), 250)
    return () => { live = false; clearTimeout(t) }
  }, [q, exclude, only])
  return (
    <div className="space-y-1.5">
      <Input value={q} onChange={(e) => setQ(e.target.value)} placeholder="type a name" data-testid="picker" autoFocus />
      {picked && <p className="text-sm">Picked: <b>{picked.name}</b> <span className="text-muted-foreground">({nice(picked.type)})</span></p>}
      <ul className="max-h-48 space-y-0.5 overflow-auto">
        {hits.map((m) => (
          <li key={m.id}>
            <button type="button" onClick={() => onPick(m)} data-testid="picker-hit"
              className="w-full rounded px-2 py-1 text-left text-sm hover:bg-secondary">
              {m.name} <span className="text-xs text-muted-foreground">{nice(m.type)} · {m.label}</span>
            </button>
          </li>
        ))}
      </ul>
    </div>
  )
}
