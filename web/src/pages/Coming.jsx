// A page that a later build step fills in (plan 11.5).
import { Section } from '@/components/kb'

export function Coming({ step, what }) {
  return (
    <Section title={`Coming in step ${step}`}>
      <p className="text-sm text-muted-foreground">{what}</p>
    </Section>
  )
}
