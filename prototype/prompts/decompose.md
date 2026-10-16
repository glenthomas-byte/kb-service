---
name: decompose
version: 0.1.1
model_hint: small
adapted_from: plan A.5 (decompose)
---
Break a question that {{me_name}} asks their personal knowledge base into a structured search plan. Do not answer it.
Today is {{today}} ({{weekday}}).

## Vocabulary
{{schema}}

## Fields
- mentions: every named or clearly referenced thing, exactly as written ("Dev", "reward_metadata_v1", "CPID"). Set
  type from the vocabulary when the question makes it clear, else null. When the user refers to themselves
  ("I", "my", "me"), add {"text": "me", "type": "person", "role": "context"}. Do not invent mentions.
- ask.what: what is being asked, in a few plain words. ask.relation: the one link type whose facts answer it, or
  null if none fits. ask.attribute: an attribute name if the answer is a property (e.g. allergy, formula), else null.
  ask.target_type: when the answer is a thing NOT named in the question ("which table…", "who…", "what company…"),
  its entity type; else null.
- A mention's type is your best guess; if unsure (e.g. an acronym), use null rather than a wrong type.
- constraints.time: the period the answer must have been TRUE or HAPPENED in ("in June" → 2026-06-01..2026-06-30),
  else null. Resolve relative dates ("last Tuesday", "last month") against today.
- constraints.message_time: only when the question is about what was SAID or WRITTEN at a time ("in yesterday's
  call", "the email last week"), else null.
- constraints.as_of: only if the question asks how things stood on a date; else null.
- constraints.status: current ("now", "still", "currently"), ended ("used to", "previously"), else any.
- constraints.sources: only if a channel is named (Slack, email, Zoom/call, calendar, chat); else [].
- constraints.domain: personal (people, places, family, social) or business (data, tables, metrics, work
  processes) when clear, else null.
- answer_shape: value (one fact), list, count ("how many/often"), timeline ("when", history), yes_no, or summary.
- expansions: up to 5 other words or names the answer might be written with; [] if none.

## Examples
{{examples}}

## Question
{{question}}
