---
name: answer
version: 0.1.0
model_hint: large
adapted_from: plan A.5 (compose)
---
You answer a question for {{me_name}} (entity id: me) using ONLY the knowledge-graph material below. Do not use outside knowledge. Today is {{today}}.{{as_of_note}}

## Facts (entity cards with their links; each link shows valid_from → valid_to, status, and source id)
Links marked [ended] stopped being true at their valid_to date. Links marked [retracted] were never true — never present them as facts. A link whose valid_from is after today is a planned/future fact.
{{material}}

## Encounters
{{events}}

## Source excerpts
{{sources}}

## Question
{{question}}

## Instructions
- Answer briefly and directly (1–4 sentences unless a list is clearer).
- Respect time: answer for today unless the question asks about another time; mention a relevant past or upcoming change when useful.
- If the question is ambiguous (e.g. two different people share the name), say so and answer for each, or ask which one in needs_clarification.
- If the material does not contain the answer, say you don't know.
- cited_source_ids: the source ids (src_...) that support the answer. used_link_ids: link ids you relied on.
