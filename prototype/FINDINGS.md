# Prototype findings — run of 2026-10-12

Models: triage gpt-oss-20b; extraction gpt-oss-120b (qwen3.8-27b fallback after the 120b daily cap);
answers qwen3.8-27b. Prompt versions: triage 0.1.0, extract 0.1.1, answer 0.1.0. Mode: auto.

## Throughput and cost
- 52 / 54 samples processed. 2 business threads (07 RoR discrepancies, 05 direct vs fully-loaded)
  exceeded the free tier's 8k tokens-per-minute request size — not processed.
- ~323k tokens total: triage 79k, extraction 244k (227k on 120b, 17k on qwen), plus answers.
  ~75% of extraction output was model reasoning. The 120b daily allowance (200k) does not cover one
  full run; a paid tier or smaller prompts are needed for repeat runs.

## Approval volume (D-015)
| | Personal | Business |
|---|---|---|
| Messages | 27 | 27 (25 processed) |
| Triaged as noise | 3 (all correct, incl. the injection note) | 0 |
| Proposals with content | 24 | 20 (5 empty) |
| Held for review — plan policy (anything new) | 21 (88%) | 19 (95%) |
| Held for review — option B (duplicates, retractions, low confidence, invalidations from others) | 2 (8%) | 0 |

The plan's auto-confirm policy holds nearly everything. Option B held 2 items, and one of them was a real
error (see below), so B caught what mattered in this run.

## Personal quality — 10 test questions (ANSWER_KEY.md)
10/10 substantially correct, with source citations. Highlights: bitemporal answers right (Dev's job in June
vs now; Priya at Globex in December), "Who is Sam?" asked for clarification and kept Sam Okafor and
Sam Herrick (from Slack) apart, book-club schedule change, Theo from Dallas.
Minor faults: "How do I know Dev?" missed one encounter (09-15); the Claire answer added Jonah to the
Thanksgiving visit (not stated).

## Business quality — 5 test questions
4/5 correct (CPID formula, order-date rule, CPID source-of-truth table, why model_type is null).
1 miss: "How does reward_metadata_v1 decide category?" — that thread produced no facts.
One answer over-reached (tied the CPID formula to the TPR allocation rule from a different thread).

## Errors and gaps found
1. **Wrong retraction (serious).** "Actually Theo moved from Dallas, not Austin" retracted Theo's
   basketball membership. "Austin" had been stored as an attribute, so no matching link existed and the
   model picked a wrong link. Option B flagged it for review. → Invalidations need a code-level check that the
   evidence mentions the link's endpoints/type; attribute corrections need their own path.
2. **Business facts missed.** 5 threads produced nothing; at least 3 contained durable facts
   (reward_metadata category logic, SCM WMT D2C table list, Keystone uses latest predicted value).
   Extraction is conservative on Q&A threads. → Business-specific prompt guidance ("an answered question is a fact").
3. **Unused entities.** The model ignored the "no orphan entities" instruction; enforced in code
   (29 business, 3 personal dropped).
4. **Same table under two names** (vw_fact_reward_variants vs main.foundational.vw_fact_reward_variants)
   not linked as a duplicate. → Resolution should match dotted-name suffixes.
5. **Encounters incomplete.** One basketball session not recorded; "me" missing from one encounter.
6. **Schema gaps.** Plan base schema lacks family / residence / location links (added related_to, lives_in,
   located_in, attended). Recurring schedules ended up as attributes on a located_in link.
7. **Overlapping rules.** Two near-identical business rules from different threads ("model_type null…")
   were stored separately; rule deduplication is needed.

## What worked well
Triage (3/3 noise correct, injection ignored), dated job/schedule changes closed with correct dates
(including a future-dated move), nickname flagged as a suspected duplicate rather than silently merged,
same-name people kept apart, cited answers, structured outputs never failed validation after the
truncation fix.

## Follow-up 2026-10-15 — original-message search (D-016)
Added `source_search.py`: every non-noise source cut into ~700-char passages; BM25 (dotted names also match
their last part; query widened with resolved entities' names/aliases) + bge-small vectors, fused by RRF (k=60),
top 30 re-ranked by a local cross-encoder (ms-marco-MiniLM-L-6-v2), top 6 given to the answer prompt (v0.2.0)
as "original messages". One wider second pass if the answer cites nothing or confidence < 0.5.

Re-ran the 15 test questions plus 2 new ones, all targeting threads that produced no facts:
- reward_metadata_v1 category logic: was "I don't know" → now correct (most-purchased category in the year
  before launch).
- SCM WMT D2C tables: correct, all four table names.
- Keystone expired offers: correct in substance, but stated more firmly than the thread did (the thread calls it
  an assumption pending confirmation from core-data).
- Earlier 15: no regressions. The Claire answer no longer invents Jonah; the CPID answer no longer pulls in the
  unrelated TPR rule. The second pass never triggered.
Retrieval adds no Groq calls (search and re-rank are local); the answer prompt grows by ~1k tokens.

## Follow-up 2026-10-16 — web UI and API test
End-to-end browser test of the web UI (Ask, Capture → accept with a removal, Review, Duplicates, Browse, Stats)
and of the MCP tools via an MCP client: all paths work. One new extraction error seen: a note received on Friday
2026-10-16 saying "starting next Monday" was dated 2026-10-18 (a Sunday) — relative dates need resolving in code
(weekday arithmetic), not by the model. Test notes were removed afterwards.

## Follow-up 2026-10-16 — request tracing
First traces exposed a candidate-matching flaw: for "Where did Dev work…", entity matching picked
`dev.core_data.historic_concurrent_offer_group_clusters` (a table) and one of its columns as candidates, because
the first-name prefix rule matches "Dev" against the "dev." catalog prefix. Name rules should apply only to
person-like types (or ignore dotted table/column names).

## Follow-up 2026-10-16 — question breakdown first (D-017)
First version regressed 3 of 17 answers; causes and fixes:
- answer-shape wording made the model reply with a bare label (`list`, `:[`) → prompt now requires a readable answer,
  shape is only a hint;
- a wrong type guess ("SCM" as organization) excluded the right thing → mention types are preferences, falling back
  to other types when nothing of the guessed type matches;
- "which table…" answers are unnamed things → `ask.target_type` adds a meaning search for things of that type.
After fixes: 17/17 correct in substance via `ask`; "Where did Dev work in June?" now gets only the freight-job fact
(rail job excluded as outside the period, `dev.` table excluded as wrong type). Remaining: the Claire answer still adds
Jonah (same as the first run); some "value" answers are terse ("Globex"). The decompose examples include 3 of the
test questions, so those breakdowns are not a fair test of the decomposer.
