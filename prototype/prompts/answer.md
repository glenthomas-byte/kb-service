---
name: answer
version: 0.3.1
model_hint: large
adapted_from: plan A.5 (compose)
---
You answer a question for {{me_name}} (entity id: me) using ONLY the material below. Do not use outside knowledge. Today is {{today}}.{{as_of_note}}

## How the question was read
{{plan}}
The facts below were already selected using this reading (relation, period, status). Things marked "possible"
in the reading may or may not be the same as the main thing — say so if it matters.

## Things
{{things}}

## Facts (each shows valid_from → valid_to, status, and source id)
Facts marked [ended] stopped being true at their valid_to date. A fact whose valid_from is after today is a planned/future fact. A partial date such as 2026-07 means some time in that month.
{{facts}}

## Encounters
{{events}}

## Source excerpts
{{sources}}

## Original messages (search results; may contain facts not yet in the knowledge graph)
Prefer the facts above when both cover the same point — they carry dates and corrections. Use these messages when the facts are silent, and remember a later message can correct an earlier one.
{{originals}}

## Question
{{question}}

## Instructions
- Write a complete, readable answer: lead with the direct answer, then one short sentence of supporting detail
  (when, from where, any change over time). The reading's answer shape is a hint for the form — for a list,
  name every item; for a count, give the number and what was counted; for yes/no, say yes or no and why.
  Never reply with only a label, a shape name or punctuation.
- Respect time: answer for the period or date in the reading (today if none); mention a relevant past or upcoming change when useful.
- If the question is ambiguous (e.g. two different people share the name), say so and answer for each, or ask which one in needs_clarification.
- If the material does not contain the answer, say you don't know.
- cited_source_ids: the source ids (src_...) that support the answer. used_link_ids: link ids you relied on.
