# Build progress

The real system is built in `kb/` from `KB_IMPLEMENTATION_PLAN.md` and `DECISIONS.md`.
`prototype/` is the disposable prototype (D-013) and is not part of the build.

Status: ☐ not started · ◐ in progress · ☑ done (tests passing)

## Phase 1 — Foundations: data model and file store ☑ (2026-10-16)
- ☑ Project setup: `pyproject.toml`, `kb/` package, config, UUIDv7, time helpers, structlog
- ☑ Data model (`kb/schema/models.py`); base schema 1.1.0 (D-026) + registry (merge, validate, coerce)
- ☑ Layout: `knowledge/` and `content/` areas, each with `indexes/` (D-019); `init_user`; sharding
- ☑ File primitives: atomic write, append-only JSON lines, zstd, per-area lock, stage-then-swap
- ☑ Nodes: entity JSON + `.md` sidecar, link externalization (D-007), merge chains
- ☑ Events and runs: monthly partitions, encounter summaries; partial-date helper (D-009)
- ☑ Name index `knowledge/indexes/names/` (D-018), bucket split
- ☑ Vectors: LanceDB entity tables (knowledge), passage + hot tables (content), digests; fake + local embedders
- ☑ Feed per area, git (knowledge only), manifests per area, embedding-model check
- ☑ Knowledge commit + content commit (D-025)
- ☑ Rebuild (both areas): temp cleanup, link-copy repair, sidecars, names, summaries, vectors, sharding
- ☑ CLI: `kb init-user / show-node / find / show-manifest / rebuild / git-log / export / seed`
- ☑ Tests: 31 unit + 5 end-to-end (120 entities, 5,500 links, 2,000 events; 3 crash points; rebuild repeatable;
  export clones identical; model switch)

Plan acceptance checklist (1.16): all items met; deviations recorded in D-025.

## Phase 2 — API server and AI tasks ☑ (2026-10-16)
- ☑ 1. Plan section rewritten for D-022 / D-023 (`540a551`)
- ☑ 2. Server skeleton (`kb/api`), service layer (`kb/services`), read tools `find`, `get_node`, `schema_get`;
  error format; local-mode user resolution; `kb serve` (9 API tests)
- ☑ 3. MCP at `/mcp` generated from REST (annotations, code+hint errors, token and caller address forwarded);
  `kb serve --stdio`; tested with the MCP SDK client over HTTP and stdio (4 tests)
- ☑ 4. Access tokens (hashed, shown once), token mode + local mode, per-user isolation, rate limit with
  Retry-After, same rules over MCP, `kb tokens create / list / revoke` (7 tests)
- ☑ 5. AI task queue (D-022): `LLMTask`, kinds registry with prompt files, per-user queue with leases and
  max attempts, result checks (JSON Schema + kind rules), follow-up tasks; tools `next_tasks`, `submit_task`,
  `release_task`, `get_task`, `task_summary`, `create_test_task` (inline); 11 tests incl. MCP round trip
- ☑ 6. Review tools: `pending`, `get_proposal`, `confirm` (edits, idempotent), `reject` (test case), `merge`,
  `reject_merge`, `split`, `schema_propose` (collects repeats, D-015), `correct` (attribute edits); `capture`,
  `feed_read`, `query_schema`, `export`; stubs `ask`, `ask_structured`, `retrieve`, `search`, `delete_node`
  (27 tools; 12 tests)
- ☑ 7. Tracing (`kb/trace.py`: every /api call over REST, MCP or WebSocket, named by tool and channel, saved per
  user once identified, X-Trace-Id, pruning) with steps in name lookup, meaning search, graph, saves, task checks,
  apply; `recent_traces` / `get_trace`; WebSocket `/ws` runs any tool with live events, `subscribe` for all
  requests, token mode (8 tests)
- ☑ 8. End-to-end test over MCP/REST/WebSocket (same results on all three), read latency on 10,000 entities
  (find ≈ 15 ms, get_node ≈ 1 ms; target < 2 s), evaluation file (10 questions, answers verified by scripted tool
  calls) + `scripts/run_mcp_eval.py` (Claude Code headless; not run — uses the owner's account), new-entity lookup
  fixed (bulk saves 3× faster, no longer slow down with store size), port 8765 switched to the new server

Plan acceptance checklist (2.12): all items met, except the evaluation runner has not yet been run with a real
agent (needs the owner's Claude account). Tests: 90.

## Phase 3 — Ingestion ☑
- ☑ 1. Source fields (`mentions`, `external_id`, structured `author` / `participants`); one ingest path
  (`capture`, `ingest_batch`); dedupe by external id, hash and within a batch; who is involved from senders /
  recipients (exact, ambiguous names skipped) and 1–6-word phrases of the text — name index only, no scans (7 tests)
- ☑ 2. Word index (tantivy, one document per passage, filters: dates, channel, domain, tier, entity, source);
  meaning search covers passages in every tier (each passage embedded once, not again on tier moves); mentions
  index (D-020) with merges / deletions applied from the knowledge feed (`apply_knowledge_feed`, cursor in the
  content manifest; called by the sweep in step 5); noise left out of search; rebuild regenerates both and replays
  merges (7 tests)
- ☑ 3. Triage as an AI task: `kb/ingest/triage.py` + `kb/prompts/triage.md`; input = message, earlier thread
  messages, candidates (mentions + meaning search ≥ 0.6), the user's own entry, known domains; checks (ids only from
  candidates, noise ⇒ not relevant, every message answered once); relevant → staged, otherwise archived as noise;
  typed notes get their task back at once, bulk imports grouped 10 per task (D-029); `stage_overdue` for
  `untriaged_policy: stage` (11 tests)
- ☑ 4. `search_messages` (words + meaning fused with RRF, same filters on both, optional entity by id or name via
  the mentions index; entity only = its messages newest first), `get_source` (full message, mention names, thread),
  `ingest_status`; word index now English-aware (common words dropped, word stems; layout version — `kb rebuild`
  after a change) (9 tests)
- ☑ 5. Sweep (`kb/jobs/sweep.py`): expire task leases; follow merges / deletions in the mentions index; triage
  tasks for inbox messages without one (after a 2-minute grace; also replaces failed tasks); untriaged policy;
  prune recent-message vectors and old traces; last_sweep + job record; each part independent, traced. Scheduler
  (`kb/jobs/scheduler.py`, APScheduler) sweeps every user every 15 min inside `kb serve` (`--no-scheduler` to turn
  off). CLI `kb sweep <user>`, `kb ingest status <user>` (8 tests)
- ☑ 6. Connector framework (`kb/connectors/base.py`: pull with cursors advanced only after storing, push,
  schedules in `content/connectors.json` run by the sweep, failures recorded); file connector (`imports/<user>/`
  only); Slack option B (D-028): `ingest_slack` — the caller's AI reads Slack and sends threads; formatting, bot
  messages skipped, re-sends recognised, cursor per channel; CLI `kb connectors run`, `kb ingest file`; live:
  2 real #cdm_support threads stored (8 tests)
- ☑ 7. End-to-end over MCP (`tests/e2e/test_phase3.py`): capture → triage → staged; injection fixture refused
  then noise; 200 Slack-shaped items stored, re-send all duplicates, 20 triage tasks; `search_messages` by word,
  meaning and entity; `ingest_slack`; every step traced; rebuild gives identical word / mentions / vector / source
  indexes after merges, noise and archiving; sweep run by the scheduler. Fix found: only kept messages teach
  domains. Live MCP walkthrough on the demo user (3 tests; 143 total)

## Phase 4 — Extraction and review ☑
- ☑ 0. Specified in full (plan Phase 4, 4.1–4.12); choices for review in D-030
- ☑ 1. Proposal fields (`notes`, `parent_id`, `proposed_events`, statuses `auto_applied` / `undone`),
  `Entity.claims`, `ProposedEntity.aliases`, `ProposedLink.when_text`; extract task (`kb/extract/extract.py`,
  `kb/prompts/extract.md`): input = message + reference date + thread + user + up to 30 candidates with their
  current / recently ended facts + schema + guidance; whole-result checks (ids only from the input, refs resolve,
  invalidations only of facts shown); triage hands kept messages on as follow-ups (3 at once, rest wait); result →
  proposal that waits for the owner (checks and auto-storing come in steps 2–4); apply handles aliases and events
  (6 tests)
- ☑ 2. Code checks (`kb/extract/checks.py`, `kb/extract/dates.py`): quotes must be in the message (fuzzy across
  lines); relative dates by code (today … next Monday … in July … 3 weeks ago); impossible / reversed dates removed;
  type synonyms; new entity type → unclassified + flag; new relation type → held; wrong direction reversed or
  dropped; unused new entities dropped; a retraction / ending must name both ends of its fact or one end plus words
  about that kind of fact (prototype error #1 refused); hedged or < 0.70 facts become claims (stored as `proposed`);
  the user added to encounters in their own notes; every change recorded as a note on the proposal (8 tests)
- ☑ 3. Resolution (`kb/extract/resolve.py`): exact name / alias with the same type, dotted table names by their
  last part (both ways) → matched by code; close names (the AI's guess, several exact matches, longer names that
  start the same, first name, near-spellings, meaning ≥ 0.80, business rules ≥ 0.92) → a `dedupe` AI task
  (`kb/prompts/dedupe.md`) as a follow-up; the extraction waits for it; same ≥ 0.97 → matched (the new name becomes
  a nickname), same below / unsure → new + suspected duplicate link, different → not-same link. Fix found live:
  "today" is now the user's day (`time.timezone`, default this computer's), not UTC's (9 tests)
- ☑ 4. Review by exception (`kb/extract/review_split.py`): ordinary items stored at once (`auto_applied`, message
  archived); each risky item waits on its own, linked to its extraction: claims (facts and changed details), possible
  duplicates (merge), retractions, ending a fact the owner stated, new entity types (entry kept `unclassified`;
  repeats join one schema proposal; approval re-types it), new relation types and facts touching an unclassified
  entry (released when the type is approved). A fact stated again adds a source instead of a copy, and confirms a
  claim (its waiting item settles). `undo_proposal` (tool) reverses one extraction. Fixes found live: possessives
  ("Dev's") now find the name; claims read as sentences; undo puts re-opened claims back on the list (10 tests)
- ☑ 5. After storing: the archived message's passages are tagged with the entities whose quotes they contain; the
  entities the extraction used join its "who's in it" list (`how=extracted`); template summaries
  (`kb/store/summary.py`) rebuilt inside the same commit for every entity a change touches (extraction, merge,
  claim, undo, re-type); the sweep gives kept messages without an extraction a task (2-minute grace);
  `ingest_status` shows extract and dedupe tasks (3 tests)
- ☑ 6. `kb/extract/direct.py`: `propose_facts` tool (the caller's AI hands in facts it found, e.g. after
  `search_messages`; shape checked first; known ids it references are accepted; same checks, resolution and review
  by exception; origin user), `reextract` tool + CLI (a message's facts again; the same message never counts twice
  as a source), `learn` task kind + prompt (cited passages, focused on the question; each passage once, recorded in
  `content/learned.jsonl`; started by Phase 5), `kb undo` CLI; one shared `process()` for every way in;
  descriptions show other details too (6 tests)
- ☑ 7. Details need a quote (or become claims); end-to-end over MCP (`tests/e2e/test_phase4.py`); rebuild equality;
  prototype samples re-run twice (`scripts/run_samples.py`, a helper agent as the client AI, 54 messages, user
  `samples`). Fixes from run 1: a new job ends the old one, dotted table names always match, first names bring up
  known people, relationships as facts (prompt 1.2.0); owner decisions D-030 items 9 (own corrections apply) and 10
  (claims on their own list). Fixes from run 2: typed details checked (a bad date no longer breaks storing), a
  failed store gives the task back for a corrected resubmit, possessives count when ending facts, cards show every
  detail and claim, a full name replaces a first name, "in July" keeps the AI's year, corrections of facts vs
  details (prompt 1.3.0) (13 tests)

## Phase 5 — Answering questions ☑
- ☑ 0. Specified in full (plan Phase 5, 5.1–5.12); choices for review in D-031
- ☑ 1. The breakdown validated against the user's own vocabulary (their types, synonyms; open channels and
  domains; limits); `query_schema` for the retrieve path with valid examples (5 tests)
- ☑ 2. Resolve (`kb/retrieve/resolve.py`): "me" → the owner; clear matches (exact, nickname, dotted name, a
  person's first name) win over vague ones; equally good matches kept and marked ambiguous (Sam → both); suspected
  duplicates come along as "possibly the same"; merged names find the kept entry; `wide` keeps vague matches (4 tests)
- ☑ 3. Gather (`kb/retrieve/gather.py`): facts of the resolved entries kept or excluded with a reason — retracted,
  wrong relation (falls back to any relation when none), outside the period (could-have-been-true), not yet known /
  not true as of a date, ended / current; claims kept and marked unconfirmed; ended and planned facts marked; the
  user's own facts only where they meet the question; context things only via the subject; encounters in the
  period that involve the people asked about; things with details and unconfirmed details (5 tests)
- ☑ 4. Message search for a question (`kb/retrieve/messages.py`, `kb/retrieve/rerank.py`): words + meaning over
  the question, its expansions and the names found, inside received-time / channel / domain; messages involving the
  things asked about first, all messages below 3 passages (D-031 item 3); local cross-encoder re-ranking (fastembed
  `Xenova/ms-marco-MiniLM-L-6-v2`; `none` / `fake` settings); unprocessed messages marked (4 tests)
- ☑ 5. `retrieve` tool end to end (`kb/retrieve/retrieve.py`): breakdown → resolve → gather → message search →
  material with citable ids (facts, encounters, passages), excluded-fact counts, notes, warnings, how_to; kept 7
  days for citation checks (pruned by the sweep); live over MCP on `samples`: Sam (both), Claire's visit (Leo's
  allergy), Loomwork (Theo as a fact, Raj from a message) (4 tests)
- ☑ 6. `record_answer` / `get_answer` (`kb/retrieve/answers.py`): citations must be in the material (else refused;
  citing nothing is refused unless asking for clarification); caveats (unconfirmed claims, unprocessed messages,
  possible duplicates, ambiguous names); Answer records saved (D-031 item 2); learn tasks for cited passages of
  processed messages that no cited fact came from (confidence ≥ 0.7), handed back as follow-ups, once per passage.
  Fix found live: the sweep retries extractions left half-done by a failed store (5 tests)
- ☑ 7. The task loop (`kb/retrieve/ask.py`, prompts `decompose.md`, `compose.md`): `ask` → decompose task (the
  user's vocabulary and examples) → retrieve → compose task (material inside); `ask_structured` → compose task;
  compose citations checked as record_answer; one wider second pass when the answer cites nothing or confidence <
  0.5; the answer recorded and its id returned in the submit reply (`refs`); learn tasks as follow-ups; `search`
  is an alias of `ask` (4 tests)
- ☑ 8. Evaluation (`scripts/ask_eval.py`): a helper agent asked 20 questions of `samples` the way Claude Code does
  (query_schema → retrieve → record_answer): **10/10 personal answer-key questions and 10/10 business questions
  correct** (prototype: 10/10 and 4/5). Fixes from it: loose matches no longer called ambiguous nor used to narrow
  the message search (B8's thread now ranks first), same-named entries told apart in caveats, clear errors for
  malformed confidence / clarification (2 tests). Known data issues left in `samples` from run 2 (Dev's rail job
  dated 2027-07; Theo's Austin retraction waiting for the owner) — both fixed in code for new extractions.

## Phase 6 — Corrections ☑
- ☑ 0. Specified in full (plan Phase 6, 6.1–6.8); choices for review in D-032
- ☑ 1. Correction operations (`kb/correct/changes.py`): retract_fact, end_fact, add_fact, set_detail,
  remove_detail, confirm_claim, not_same, same, split, answer_only, ask_owner (alone); checks — ids exist, a fact
  must belong to an entry involved (the answer's or one named), types / directions / dates, claims really
  unconfirmed, same-type merges, split facts belong to the entry; `correction_schema` tool with examples (4 tests)
- ☑ 2. Applying (`kb/correct/apply.py`): the owner's words stored as a `correction` message (the source); one
  correction proposal applied at once (`auto_applied`, by the owner) — end / withdraw / add facts, fix dates (new
  `fix_dates`), set / remove details, confirm claims — summaries in the same commit; messages of withdrawn facts
  marked disputed (`content/disputed.jsonl`), flagged on facts and passages and as answer caveats; waiting items
  about the same facts settled; merge / split / not-same through their own functions; undo reverses everything
  except identity operations (and clears disputed marks). Live on `samples`: Theo's Austin withdrawn (the waiting
  retraction settled), Dev's rail job re-dated 2026-07 (6 tests)
- ☑ 3. Every correction (and "answer only") kept as a `TestCase(kind=correction)`: question, plan, answer, cited,
  the owner's words, the operations; correcting an answer returns fresh material (`answer_again`) to answer the
  same question again; `kb corrections <user>` lists recent corrections (1 test)
- ☑ 4. `classify_correction` task (`kb/correct/classify.py`, prompt): `correct` with only the owner's words returns
  the task (the answer, its entries with their facts and claims, the format and examples); its result checked and
  applied exactly like a client's changes; the submit reply carries the outcome (`refs.correction`). The Phase 2
  shorthand `key=value` now applies at once (D-032) (2 tests)
- ☑ 5. Evaluation: a helper agent made 9 corrections on `samples` the way Claude Code does (ask → answer →
  correct → answer again): job ending, two different Theos, a wrong detail, quitting a club, an unclear one (asked
  the owner first), confirming a claim, a wrong birthday, answer-only, a merge — **all 9 applied as expected**.
  Fixes from it: a fact has ended once its end month has begun ("quit in October"); summaries keep facts that end
  later ("until 2026-11"); confirmed detail claims leave the unconfirmed list; merges carry detail claims and their
  waiting items over, and encounters of merged entries count for the kept one (1 test)

## Phase 7 — Timeline ☑
- ☑ 0. Specified in full (plan Phase 7, 7.1–7.8); choices for review in D-033
- ☑ 1. Events generalised (`Event.kind` from the schema, `title`, `ends_on`, `at`, `status` happened / planned /
  cancelled, `place_id`, `series_id`); base schema 1.2.0 with `event_kinds` + synonyms, new kinds by approval
  (`add_event_kind`), checked on commit; `Link.ended_by` (end unknown) — not current, ended in gather, "ended by"
  in answers, out of summaries; plans and cancellations not counted as encounters; old data loads unchanged (4 tests)
- ☑ 2. Extraction learns the timeline (prompts 1.4.0): events of any kind with title / status / place / time;
  kinds from the schema (synonyms; unknown → other + an approval request; approval re-files them); anything after
  the message date is planned; a later message about the same social occasion (shared people, ±3 days) settles the
  plan (happened / cancelled) instead of adding a second event; `ended: true` → `ended_by` the message date; events
  are append-only versions (latest wins; undo withdraws or restores). Live on `demo`: the planned Thanksgiving
  visit became happened from a dinner message (4 tests)
- ☑ 3. Recurring schedules: rule language (`kb/timeline/rules.py`: daily, weekly, every N weeks, monthly nth /
  last weekday, monthly day, yearly; strict parsing; month ends and 29 Feb handled), `Series` records (git) with
  projected dates (`kb/timeline/series.py`); extraction (prompts 1.5.0) gives schedules, cards show existing ones,
  a change names `replaces` (or the same group's schedule of the same kind) → the old one ends (`valid_to`,
  `replaced_by`), history kept; bad rules dropped; undo restores; "from November" understood (3 tests)
- ☑ 4. `timeline` tool (`kb/timeline/timeline.py`): events in a period for a person / place / group and kinds
  (synonyms), with counts, last happened, next planned; past plans marked; schedule dates projected forward; a
  "happened" event dated in the future reads as planned. Questions: `constraints.event_kinds`; gathered events carry
  kind / title / status / past_plan / place; schedules of the things asked about with next dates (citable);
  answer caveats for planned, past-plan and cancelled events; compose prompt 1.1.0 (3 tests)
- ☑ 5. Corrections for the timeline (`event_status`, `event_date`, `add_event`, `add_series`, `end_series`; undo
  restores). Evaluation: a helper agent asked 6 timeline questions and made 2 corrections on `samples` the way
  Claude Code does — **all 10 correct** (last saw Dev 15 Sep; Claire's plans; next book club; basketball weekly;
  old job Northwind; September; Thanksgiving cancelled → 24 Dec; book club schedule → next 12 Nov 19:00). Fixes
  from it: dated "event" entries (Grandpa Walt's 90th) appear in the timeline; correcting an event keeps its
  original message as the source; plainer caveat for corrected messages (2 tests)

## Phase 10 — Background jobs and schema governance ☑
- ☑ 0. Specified in full (plan Phase 10, 10.1–10.6); choices for review in D-034. Schema priors (common world
  knowledge across users) recorded for later as Phase 14 (plan A.14)
- ☑ 1. Job registry (`kb/jobs/registry.py`): jobs run when due from the sweep, recorded (last run in the content
  manifest, JobRecords), traced; failures recorded and retried when next due; `kb jobs run|status`.
  `identity_reminders` (weekly: suspected duplicates unanswered 14 days → flagged reminder, first on the owner's
  list, once a month) and `promote_details` (weekly: free-form details on ≥ 5 entries of a type → one suggestion,
  never repeated). Live on `samples`: "notes" on 13 tables suggested (4 tests)
- ☑ 2. Monthly close-out (`kb/jobs/close_month.py`, job checked daily): months older than this month and the last
  → yearly summaries (people's `encounter_summary`, following merges) and the month's events (all versions)
  compressed into the archive; late events folded in on the next run; idempotent; events and answers identical
  before and after. Live on `samples`: August closed, 13 timeline items before and after (3 tests)
- ☑ 3. Vocabulary changes applied properly: entries are re-typed in place (same id; files, ids map, name index,
  vector and the type on every fact at both ends change in one commit; refused with a reason if a fact would
  break); relations widened by approval (`add_link_endpoint`), suggested automatically when a fact waits only for
  that (after a new type is approved, or when one end's kind is not allowed) and the waiting facts released on
  approval (let go if it is rejected); renames of the owner's own terms (old name kept as a synonym, data moved in
  the same commit); base schema 1.3.0 (`derived_from`, `reads_from`, `writes_to`; `defined_in` → `defined_by`).
  Live on a copy of `samples`: Biscuit re-typed to pet in place, related_to widened, pet → animal renamed (8 tests)
- ☑ 4. Backups and restore (`kb/jobs/backup.py`): daily `backup` job (knowledge bundle with all history + message
  archive, under both locks; last 14 kept; same-day run replaces), `kb backup`, `kb restore <folder> --as <user>`
  (history kept, every index rebuilt, compared with the backup's record), weekly `restore_check` into a scratch
  user that is then removed (never seen by the scheduler). Live on `samples`: restored and matched (141 entries,
  65 messages) in ~9 s (4 tests)
- ☑ 5. Evaluation on `samples`: "pet" approved → Biscuit re-typed in place (same id; Tom and Rachel Henderson's
  "owns" facts follow); nothing was waiting for `related_to` to be widened (Biscuit's facts used "owns"), so it was
  not widened on real data (tested on a copy and in tests); August closed, nothing newer due, timeline identical
  (15 items); backup restored as a new user: 20/20 evaluation questions got identical material (facts, encounters,
  passages, order) and an identical timeline; restored copy removed. Live: the scheduler ran all five jobs for every
  user (backups made, restore check matched). Also: the manifest's schema version now follows the base (1.3.0)

## Phase 9 — Quality ☑
- ☑ 0. Specified in full (plan Phase 9, 9.1–9.9); choices in D-035, all 5 accepted
- ☑ 1. Expectations (`kb/quality/expect.py`): YAML sets checked by a loader that refuses badly written ones
  (syntax, unknown types / relations, unknown messages, breakdowns with warnings, duplicate ids, missing questions).
  Checks: entries, facts (status, dates, details, either direction), details, says (wording-tolerant), same /
  different / asks-same, events, nothing-stored; questions (key points, must-not, citations); corrections with
  operations naming entries (@Name, @fact, @from, @event). Personal set in the repo (`quality/personal/`: the 27
  fictional notes, 99 message checks, 22 questions incl. timeline, 10 corrections); business set outside the repo
  (`samples/quality/`: 55 checks, 10 questions, 1 correction). Sample reading shared (`kb/quality/samples.py`) (14 tests)
- ☑ 2. Recordings (`kb/quality/record.py`, `kb quality record <user> <set>`): the AI's answers kept under keys that
  survive a replay (per message for triage / extraction — batches split — per name pair for duplicate checks, per
  question for answers, all answers to a question in order); ids inside answers saved with what they stood for
  (entry, message, fact, event, schedule); an id-free digest of each input to spot "input changed". Tasks keep
  tokens when the executor reports them (`usage` on submit_task). First recordings from `samples`: personal (27
  triage, 24 extractions, 3 duplicate verdicts, 18 questions; in the repo) and business (27, 26, 10, 10; outside).
  T6 has no recorded answer (answered without record_answer in Phase 7). Business thread 04 check removed (an open
  investigation: storing nothing is fine) (4 tests)
- ☑ 3. Replay runner (`kb quality run <set>`): a scratch user, the clock at the set's date, messages through the real
  pipeline, every AI step answered from the recording (ids translated by what they stood for; triage mentions not
  offered this time dropped), message checks, questions (retrieve → recorded answer → record_answer; lost
  citations reported), corrections (@refs resolved, applied, checked, asked again); numbers per domain and a report
  compared with the previous run (`<set folder>/runs/`). Check kinds: entries, facts, details, says, same /
  different / asks-same, events, nothing, waits (a withdrawal held for the owner, D-030 item 9). Owner corrections now
  save checks in names + domain on their test case; `kb quality owner-checks <user>` and a weekly `owner_checks` job
  re-check them. Replays use the real local models (the fake embedder offers the AI other candidates).
  Results: personal 172/175 (two genuine extraction misses: "old job at Northwind" kept current, Priya's Acme job not
  ended in November; T6 has no recorded answer); business 85/85. **Found and fixed a regression:** a loose match's
  possible duplicate narrowed the message search to the wrong thread (B7 lost its passages) (20 tests)
- ☑ 4. Gate (`tests/quality/`, `kb/quality/gate.py`): the personal set replayed once per test session (real local
  models, ~40 s with the gate tests); fails when a check that passed in the baseline fails or disappears, when wrong
  items / merges rise, or on gaps. Baselines beside each set (`expected.baseline.json`: 172 passing, 3 known
  failing; business 85 passing, outside the repo), written deliberately with `kb quality baseline <set>`;
  `kb quality run` also reports and exits non-zero when worse. A broken quote check fails the gate (tested). MCP
  evaluation 10 → 20 questions (timeline, schedules, withdrawn facts, unconfirmed claims; fixture extended; all
  reachable by composing tools, scripted test) (4 tests)
- ☑ 5. Live runs (`scripts/quality_live.py`): helper Claude agents as the client AI (seeing only what a client
  sees), results checked as they arrive, a new recording saved. Personal live: messages 86/89 (same two misses as
  the recorded run + "never true" for Austin could not be expressed: the fact had ended, so it was not shown to the
  AI), answers 22/22, corrections 10/10. Business live: 53/54 (a rule dropped because its only link was refused —
  **fixed**: entries carrying a statement / definition are kept), answers 10/10, correction 1/1. Checks refined
  where they were stricter than the expectations meant (details kept on facts, either-direction ownership, any
  attribute, "Sept 15", main names win over AI-given aliases in pair checks); replay matches entries by every name
  they had and prefers the task's candidates. Open findings for the owner: AI-given aliases can silently blend two
  entries (cube table / cpid table, two model_type columns); ended facts are not offered for "never true";
  business keeps 20 unconfirmed claims (5 tests)
- ☑ 6. Findings (D-036, all 4 accepted; plan 9.10): a name the AI gives an entry that is another entry's name is
  not added — same type → possible duplicate on the owner's list; ended facts (5 most recent, incl. "ended by")
  are shown to the AI so "never true" can retract them (replay: the Austin withdrawal now waits for the owner); the
  two "consistent misses" were code — the quality check ignored `ended_by`, and the new-job rule read the fact
  from the employer's card — both fixed, instructions 1.6.0 with the two examples; unconfirmed claims grouped by
  thread with confirm / reject a group at once (`claim_groups`, `decide_claims`; web buttons in Phase 11).
  Replays: personal 172/175 (note_09 needs a new recording — the old model did not mark the job ended; P4 loses
  its Acme citation because Acme now correctly ends in November; T6 unrecorded), business 85/85. 320 tests pass.
  Live run with instructions 1.6.0 (helper agents, ~232k + ~285k tokens): personal messages 85/89 (now passing:
  Northwind ended, Acme ends in November, the Austin withdrawal waits for the owner, Dev's logistics detail, Devin
  asked about; now failing, AI variation: Biscuit kept as a detail of the Hendersons, the long run dated "September"
  only), answers 22/22, corrections 10/10 (C7's check widened to accept "03-15"); business 53/54 (a table with only a
  notes detail and no fact was dropped — open), answers 10/10, correction 1/1, still 20 unconfirmed claims (now
  decided by thread).
- ☑ 7. D-036 item 5: a new business entry with a quoted detail is kept without facts — replaying the business live
  answers now finds 54/54. Follow-up: replaying a live recording loses some passage citations (long Slack threads:
  retrieval picks slightly different passages), seen before this change too.

## Phase 11 — Web app ☑
- ☑ 0. Specified in full (plan Phase 11, 11.1–11.6); choices in D-037, all 6 accepted
- ☑ 1. Serving and shell: the server serves the built app at / (files as routes ahead of MCP, which takes the rest);
  `kb web build`; new read tools `overview`, `list_nodes`, `list_answers` (REST + MCP); the prototype's pages
  removed; new API client (real routes, errors with hints, token), WebSocket client (token, stops when refused),
  page addresses in the hash, header counts refreshed by the live feed after any change, sign-in in token mode,
  a first Status page. Checked in a browser on the samples user (counts, live refresh, phone width, wrong token
  refused, no console errors). Playwright installed for the browser tests (optional `web-test` dependency)
- ☑ 2. To review: waiting items (reminders first) and unconfirmed claims by thread; a possible duplicate shows both
  entries side by side (swap which name is kept) with Same — merge / Different; vocabulary changes and other items
  with Yes / No; claims one by one or Confirm all / Reject all; the message(s) with the evidence highlighted; the
  next item opens after a decision. Server: "never true" / "ends your own fact" items name the fact; Slack thread
  groups titled "#channel · what was asked"; entries come with the names their facts mention; invalidation
  quotes highlighted. Clicked through on a copy of the samples (6 items → 3, 29 claims → 25, header counts
  follow), phone width fits, no console errors
- ☑ 3. Memory and Entry: find by name / nickname / meaning, browse by type (recent first or by name); an entry's
  details (unconfirmed marked), facts current / planned / ended / withdrawn with their sources, events, messages;
  quick fixes built in web/src/lib/fixes.js and sent through `correct` (never true, it ended…, dates…, confirm,
  edit / add / remove a detail, add a fact, same as… / not the same as…, event happened / cancelled / date…), each
  with Undo in its toast (merges excepted). Test: every fix's exact operations applied and undone over REST
  (undo withdraws an added fact; a date fix rewrites the event on its new day). Clicked through on a copy of the
  samples; found and fixed a search loop in the entry picker (a new array each render re-ran the search and hit
  the rate limit); phone width fits; no console errors
- ☑ 4. Timeline and Messages: the timeline by month for a period (quick ranges or dates) and for one person,
  counts per kind, last happened / next planned, "not confirmed" for passed plans, happened / cancelled buttons
  (happened only once the day has come); message search by words and meaning (snippets rendered safely),
  "involving" a name, write a note (its sorting task is given back to the queue for the owner's AI, not held by
  the page), what is coming in; one message with who it involves, how it was sorted and every fact taken from it
  with its quote. Clicked through on a copy of the samples, phone width fits, no console errors. Noticed: a dated
  entry of type "event" (Grandpa Walt's 90th) shows only when the timeline is filtered by someone linked to it
- ☑ 5. Answers and Activity: answers newest first with search; one answer with its breakdown in words, every
  citation in words (from its material while kept, else from memory now — `get_answer` now returns `citations`,
  also useful to the owner's AI), caveats, and the path taken (answers now keep `trace_ids`: the request that
  gathered the material and the one that recorded it; earlier answers say it was not kept); Activity lists every
  request (web, the owner's AI, API, scheduler) and adds new ones live, "only changes" filter; one request step
  by step in the prototype's trace view. Clicked through on a copy of the samples (a new answer recorded over the
  API showed its two traces), phone width fits, no console errors. 323 tests pass
- ☑ 6. Status completed (connectors: configured ones with Run now, pull once from any; the vocabulary: kinds of
  entries, relations with their ends, other words, the owner's own marked); browser tests in tests/web (marker
  web, skipped unless `pytest -m web`): clear a possible duplicate and a claims group, withdraw a fact and undo
  it, follow a citation from an answer, see a request appear live, every page without console errors or failed
  requests and within phone width — 4 pass. They caught a page reading the next page's address while being
  left (an answer asked for with an entry's id): the app now has one shared address. README: the web app

## Phase 13 — Scale and operations
- ☑ 0. Specified in full (plan Phase 13, 13.1–13.9); choices in D-038, all 7 accepted
- ◐ 1. Scale benchmark (`kb bench`) at 1k / 10k; limits written into plan 13.1 — one server is enough at 10k
  (question p95 84 ms, storing a message 33 ms, its facts 355 ms). Fixed on the way: proposal scan per message (open
  proposals index), two commits per extraction, an extra git process, passages re-embedded on archive, busy entries
  re-embedded per fact (stable vector text; quality gate held), triple embedding on arrival (cache), no compaction
  (daily job + during imports), rebuild / restore holding a whole user in memory (batches, streams). Reports in
  bench/reports/. The benchmark is resumable (state every 100 messages). Session 1 (10k) done 2026-10-19: question
  p95 79 ms, storing 27 / 313 ms, rebuild 62 s; rebuild memory 2.5 → 1.3 GB (long texts embedded 8 at a time).
  Sessions 2 (30k) and 3 (50k) done 2026-10-19/20: storing facts 570 → 872 ms, listing entries 954 ms at 50k;
  fixes in plan 13.10 / D-039 (accepted). D-039 item 1 built 2026-11-01 (sources capped: first + owner's + latest
  10, rest counted; rebuild converts). Item 2 built 2026-11-01 (256 groups, not months; rebuild moves old files). Item 3 built 2026-11-01 (entries index). Session 4 (75k) done 2026-11-03: listing 954 → 11 ms, storing still slowing (1,124 ms); profiling found the feed rewritten by every commit — D-039 item 5 built (storing 0.6 s at 75k). Session 5 (100k) done 2026-11-04: storing facts 765 ms (down from 1,124 at 75k), listing 15 ms, retrieve p95 185 ms, rebuild 9.8 min, restore 17.6 min. D-039 item 4 not needed for storing (get_node 178 / 349 ms is the one still growing).
  Benchmark complete.
- ☑ 2. Removing: `delete_node` (was a placeholder) and `delete_source` (REST + MCP, destructive) — out of every
  index at once, undo for 14 days with `undo_proposal` (facts back with their earlier status, events restored),
  a removed message kept in content/removed/ and recognised if imported again (also after rebuild), cut to its
  id after 14 days (`purge_removed`, daily); removed things answer 404 with the undo in the hint; answers say
  "since removed". Web: Remove… on Entry and Message pages, Undo in the toast and on the removed page. Tests:
  tests/unit/test_remove.py (5) and a browser test
- ☑ 3. Erasing: `kb erase <user> --entry|--message <id>` (typed confirmation): removed as in step 2, then the
  tombstone cut to id + type (an entry) or the message's provenance stripped and its removed copy cut now; the
  knowledge history rewritten with git filter-repo (names as whole words, quotes, values → "[erased]", old objects
  pruned); operational files holding it deleted (tasks, material, traces); every backup deleted and a fresh one
  taken; rebuild + compaction; erasure log knowledge/erasures.jsonl (kind, id, when, by). Undo refuses an erased
  entry. Tests: tests/unit/test_erase.py (3) — every object in the history, the backup bundle, searches
  Complete erase built 2026-11-05 (D-040 item 1): `--complete` erases every message about the entry and the
  leftovers the owner picks from a preview; backup count and copies out of reach shown first (item 2).
- ☑ 4. Tokens expire (auth.token_days 90), note their last use (hourly), rotate (`kb tokens rotate`, old one a
  grace day) and have a role (operator for step 5); every setting from KB__SECTION__KEY; server.host / port /
  cors_origins / shutdown_seconds; `GET /ready` (data folder, schema, users' stores; encryption reported);
  graceful stop (requests and a running sweep finish); encryption check (FileVault / dm-crypt) logged at start,
  on /ready and as a warning on Status. D-040 (built, owner to review). Tests: tests/unit/api/test_operations.py (7)
- ☑ 5. `GET /metrics` (Prometheus text: requests by tool/channel/status, latency, commit and index-write
  durations, per user AI tasks waiting + oldest age, backlog age, job runs and failures in a row, restore check,
  disk, entries, errors; kb/metrics.py); deployment/alerts.yml (the six alerts of 13.4); operator tokens and
  `/api/admin/users[/<id>]` (counts and ages, no content; not MCP tools); web Operators page (operator token, or
  local mode). Tests: tests/unit/api/test_metrics.py (4) + a browser test
- ☑ 6. deployment/: Dockerfile (web app + model at build, settings by environment, /ready health check, SIGTERM),
  compose.yml (+ Caddy TLS proxy, volumes for data and backups), Caddyfile, alerts.yml, README (steps), check.sh
  (the container's settings on this machine: ready, tokens, metrics, backup + copy, clean stop — passes; no Docker
  here, so the image is not built). Backups: `backups.copy_command` copies each one elsewhere (a failed copy fails
  the job). KB_ROOT sets the deployment root. What the benchmark showed must move first was fixed in place (D-039)

## Phase 8 — Connectors (email, calendar, calls, contacts)
- ☑ Built 2026-11-03 on Claude's picks (D-041, owner to review). Push tools ingest_email / ingest_calendar /
  ingest_transcript / ingest_contacts; file importers mbox / ics (recurrences expanded, moved and cancelled
  instances) / transcript (.vtt .srt .txt) / vcard; calendar and calls on the timeline at once, a moved event
  withdraws its earlier date (indexes/calendar.json, rebuilt); contacts as import proposals (matched by email);
  base schema 1.4.0 (person email, phone, birthday as text); backfill pages of 200 with "done/total" cursors.
  Tests: tests/unit/ingest/test_phase8.py (8); quality gate held (it caught birthday typed as a date)

## Phase 12 — Server AI executor (optional)
- ☑ Built 2026-11-03 on Claude's picks (D-042, owner to review): providers anthropic (SDK, structured output,
  refusal fallback) and groq (HTTP); executors order of preference ([client, server] waits 30 min for the client);
  models by size; daily budget per user (ledger, spend on /metrics and Operators); one repair of a rejected
  result, else given back to the client; every minute in kb serve when server_provider is set; `kb tasks work`.
  Off by default. No live call made. Tests: tests/unit/tasks/test_server.py (10)

## Phase 14 — Schema priors (common world knowledge)
- ☑ Built 2026-11-03 on Claude's picks (D-043, owner to review): shared priors.json (schema.org / Wikidata);
  chains (lives in Boulder → Colorado → USA, works within, part of), family both ways and through one person,
  expectations as notes, type hierarchy for the owner's own types; inferred facts at question time only, caveat
  when cited; priors_get / priors_set (switch off per user). Tests: tests/unit/retrieve/test_priors.py (7);
  quality gate held

## Web start page (D-047) ☑ 2026-11-09
Home first (incoming data by stage, then questions newest first), a request's search flow (context, names
matched, facts, meetings, word / meaning hits, merged, re-ranked, answer), user picker in local mode. Tests:
tests/unit/test_requests.py (4), tests/web (8). Next: the owner reviews the pages.

## Sign-up and access (D-057, roadmap #1) ☑ 2026-12-05, except the real-Google trial
Built step by step (2026-12-03 to 12-05); the laptop stays in local mode.
1. Accounts and invites.
2. Sign in with Google for the web.
3. The memory signs in AI apps (OAuth 2.1 for MCP).
4. Contexts follow the key.
5. The Access page.
6. README guide ("Sign-in and access: Google mode").

Details are under D-057 Progress.

Tests: test_access (7), test_google_signin (18), test_oauth (20, including the official MCP client connecting by
itself), test_key_contexts (10), test_key_contexts_api (4), test_access_page (4), and 2 browser tests.

**Next:**
- The owner creates the Google client and fills in config.local.yaml.
- A real sign-in on localhost.
- Connect Claude Code through the sign-in.

**Known gaps** (in D-057): tools refused to limited apps; memory-wide counts in overview; contacts split by
domain on store.

## Secrets never stored (D-058, roadmap §2.1) ☑ 2026-12-05
- Code removes keys and passwords from every new message before it is saved (`kb/ingest/scrub.py`, called in
  `ingest`); a marker takes each one's place and the original is never written.
- Also cleaned: calendar titles and locations, call titles, contact notes and titles, the owner's correction words.
- Replies say how many were removed (ingest, store, Slack and email pushes); the message page and Home+ show it.
- Messages stored before are left alone (owner's choice).
- Tests: test_scrub (34, including a check that the made-up secrets appear nowhere on disk, history included).
- **Known gap:** a correction that sets a detail on an entry (e.g. a value typed as a "wifi password" detail) is
  not cleaned; only messages and the fields saved beside them are.

## Never-store rules (D-059, roadmap §2.2) ☑ 2026-12-05
Built in 4 steps, each shown to the owner.
1. The rules and the check at the doorway (`kb/services/never_store.py`, called in `ingest` after the context is
   known, before secrets are removed): levels Everywhere / context / compartment; counts only; replies say what was
   dropped (ingest, store, Slack and email pushes, notes). A dropped calendar message makes no timeline entry.
2. AI apps suggest (`suggest_never_store`, the one new AI tool): a review item the owner accepts (level and
   conditions can be changed) or rejects on the web. confirm/reject, and every rules route, refuse AI apps.
3. The web: the "Never store" section on the Connectors tab (by level, add / edit / remove, counts), starter lists
   (Health, HR, Legal, Money; off), "Try it"; the review item for a suggestion.
4. Docs.

Tests: test_never_store (20), test_never_store_api (3), one browser test (16 of 16 pass). The list of AI tools
(D-050) now includes suggest_never_store.

**Known gaps** (in D-059): label conditions cannot be tried on stored messages; topics are matched by phrases only;
a rule whose context is removed stays listed but no longer applies.

## Per-user encryption (D-060, roadmap §2.3) ☑ built 2026-12-14, switched OFF
Built in 4 steps, each shown to the owner; `encryption.mode` stays "off" until the owner has tested it thoroughly.
1. Keys (`kb/crypt/keyservice.py`, `datakeys.py`): a data key per memory, stored only locked by the key service
   (local-file for testing) and by a recovery key shown once; kept in working memory 5 minutes; "locked" when the
   key service is away.
2. The locked folder (`kb/crypt/lockedfolder.py`): an encrypted disk image per memory on macOS, opened at its usual
   folder; switching on and off is a checked move with a backup first.
3. Locked backups (`kb/crypt/lockfile.py`, `kb/jobs/backup.py`): restore through the key service or the recovery
   key; weekly drill; `kb encryption drill`.
4. Whole suite with every memory locked (545 pass; 3 expected backup-name failures, 2 known date-bound ones);
   speed comparison; docs.

Tests: test_datakeys (10), test_lockedfolder (7), test_locked_backups (5).

**Results to decide on:** reads unchanged; writes (taking facts) +50%, rebuild +21%, restore +88% on macOS disk
images; a locked memory's image grew to 564 MB against 46 MB plain (images don't give back deleted space). Linux
(fscrypt) and AWS/Google key services not built (step 5).

## Later phases
Wanted (owner 2026-11-04, not scheduled): documents kept on purpose — original file kept, text into the existing
passage store (vectors + words), a document entry, "keep this attachment" from email (D-041 item 3).
Contexts (D-044) built 2026-11-06, reviewed 2026-11-09 (D-046). Still to do: erase a whole context at once; contexts
on the web pages.
When the VM exists: a local AI (Ollama / vLLM) that connects as a client over MCP like any AI app — not the server
executor, which stays unused (D-048, D-049).
Wanted (owner 2026-11-25, later): **redesign the web UI to be intuitive** — a key aspect, not a polish item. The
D-047 start page (incoming data, then questions) is the first step only; the owner finds the pages hard to
follow and wants them redesigned around how the memory is used, walked through with the owner page by page.
Later enhancement (owner 2026-11-05): reference data to identify and categorise entries the messages do not
explain — first a place directory (GeoNames, offline: "Boulder is in Colorado", marked as from the directory,
ambiguous names asked), then any other such data found to be needed. Needed so questions like "who do I know in
Colorado?" are found by the service, not by sending every entry to the AI (D-043 item 3).
Later enhancement (owner 2026-11-05): more reasoning (D-043) — family beyond one person (cousins, great-, in-laws
through a spouse); reporting lines (reports_to chains: "who is in Dev's org"); dates carried through chains
("lived in Colorado 2019–2021"); rules the owner adds; expectations offered as review questions; past answers flagged when a fact
behind them is corrected or ended.
Later enhancement (owner 2026-11-05): archived messages on S3 / object storage — a storage driver chosen by a
setting (`content_store: local | s3`), inbox and indexes stay on local disk, `kb content move --to s3://…` with a
check (D-024 item 3). Built now: `storage.content_root` for another or mounted disk.
Deferred: chat channels, voice client.
