# Decisions

Implementer decisions and deviations from `KB_IMPLEMENTATION_PLAN`, with rationale. Each entry records what was decided, why, and where the plan was updated.

Status values: **accepted** (in effect), **pending review** (applied to the plan, awaiting owner review), **superseded**.

---

## D-001 — Derived files contain no wall-clock time

**Status:** pending review · **Date:** 2026-10-11 · **Plan:** 1.7, 1.8, 1.13

`index.json` carried `built_at`, which made `rebuild` output differ between runs and contradicted the repeatable-rebuild requirement in core concept 2.6 ("Truth vs. derived"); see also D-012, which relaxes that requirement to content equivalence. It is replaced by `source_max_updated_at` (max `updated_at` of indexed nodes), which is still useful as a staleness marker but is a pure function of the data. General rule for derived files: no wall-clock timestamps, collections sorted by id, JSON with sorted keys. Rebuild run times are recorded only as `JobRecord`s in the manifest, which is truth and excluded from determinism checks. Lance tables may embed version/UUID metadata in their files, so determinism for vectors is defined on row content via `table_digest` (rows sorted by key, values hashed) rather than file bytes.

## D-002 — `Manifest` declares all fields up front, split into truth and derived

**Status:** accepted · **Date:** 2026-10-11 · **Plan:** 1.1.7, 1.13, 3.9

Later sections used manifest fields (`cursors`, `sources_by_hash`, `tiers`, `last_sweep`, `derived_dirty`, `sharded_types`) that the Phase 1 model did not declare; with `extra="forbid"` they would fail validation. All are added in Phase 1 with defaults, plus `git_pending` (D-003). `counts`, `tiers` and `sources_by_hash` are derived and overwritten by `rebuild`; everything else is truth. `cursors` in particular must be truth because Slack positions cannot be reconstructed from the store. `jobs` is capped at the last 100 records.

## D-003 — `CommitSet.git` controls deferred commits; flush on timer and sweep

**Status:** accepted · **Date:** 2026-10-11 · **Plan:** 1.12, 2.6, Appendix D #5

Section 2.6 referenced `git: "defer"` but `CommitSet` had no such field. Added `git: Literal["now", "defer"] = "now"`. `defer` is accepted only for sets touching `sources_update` (resulting tier inbox/staged), `hot_delete` and `feed`; anything graph-affecting or any move into `archive/` must commit immediately, so graph history in git is always exact. A deferred commit sets `manifest.git_pending`; the next `now` commit stages all tracked changes and clears it. `jobs.git_flush` runs every 5 minutes and at the end of every sweep. This resolves open decision D5 ("both"): the timer bounds data-at-risk independently of sweep health, and the sweep flush keeps git tidy after bulk tier moves. Owner note: raw inbox/staged material is low-stakes until it is categorised and archived — which is exactly where commits become immediate.

## D-004 — Feed ops are an enum including the full source lifecycle

**Status:** pending review · **Date:** 2026-10-11 · **Plan:** 1.10, 3.6

Section 3.6 emitted `source.moved`, which was not in the op list. Ops are now a `FeedOp` `StrEnum` (typos fail validation) and include `source.created` (inbox write), `source.moved` (inbox → staged), `source.archived` (any move into archive, including noise), and `source.disputed` (Phase 6). This lets a feed consumer follow every source end to end.

## D-005 — `Entity.merged_into` is a first-class field

**Status:** accepted · **Date:** 2026-10-11 · **Plan:** 1.1.2, 1.5, 2.4 (`merge`)

The `merge` tool tombstoned the dropped entity "with `merged_into`", but `Entity` had no such field. Added `merged_into: Id | None`, valid only with `tombstone=True` (model validator). `load_node(follow_merges=True)` — the default for `get_node` and resolution — follows the chain (≤ 10 hops, cycles raise), so ids held by clients, the feed, answers, and test cases keep resolving after a merge. Splits need no equivalent because the original entity stays live.

## D-006 — `unclassified` is a reserved base entity type

**Status:** pending review · **Date:** 2026-10-11 · **Plan:** 1.2, A.4, A.9

Phase 4 emits entities with `type="unclassified"` and a `suggested_type`, but the base schema had no such type, so `commit` validation would reject them. It is added to the base schema as `reserved` with attributes `suggested_type` and `notes`. It may only be an endpoint of link types that use `"*"`; extensions cannot redefine it; any proposal containing one is never auto-confirmable. When a schema proposal adds the suggested type, Phase 9 migration re-types the nodes in place (same id, provenance `recorded_by="job"`).

## D-007 — Bounding high-degree nodes

**Status:** accepted · **Date:** 2026-10-11 · **Plan:** 1.1.2, 1.2, 1.5, 1.13, 1.15, 6, A.8

Storing every link on both endpoints is kept (it makes a node file self-describing), but two measures bound node size, with the user's own "Me" node as the expected worst case:

1. **Links are structural, not per-occurrence.** Individual interactions are `Event`s. The `encountered` link is one rollup per pair with attributes `count`, `first`, `last` (replacing `at`, `on`, `count`), maintained by monthly close-out.
2. **Link externalization.** When a node exceeds `storage.inline_links_max` (default 2,000), its links move to `<type>/nodes/<id>.links.jsonl` (truth, sorted by id); the node JSON keeps `links_external: true` and per-type `link_counts`. `load_node` hides this from callers. Externalization is one-way; `rebuild` verifies counts. The Phase 1 E2E fixture adds a 5,000-link node to exercise this.

## D-008 — `runs/` has its own folder, shares the events implementation

**Status:** pending review · **Date:** 2026-10-11 · **Plan:** 1.3, 1.6

The layout showed `runs/` as a separate folder while 1.6 said runs "use the same module". Both hold: `events.py` functions take a `kind` parameter that selects `events/` or `runs/`. Separate folders keep high-volume encounters and process runs independently closable and searchable.

## D-009 — One helper defines partial-date ordering

**Status:** pending review · **Date:** 2026-10-11 · **Plan:** 1.6 (`kb/timeutil.py`)

`PartialDate` allows `YYYY`, `YYYY-MM`, `YYYY-MM-DD`, which makes comparisons like `"2026" < "2026-10-02"` ambiguous and `is_current` underspecified. All comparisons go through `timeutil`: `period_start` / `period_end` expand a partial date to the first / last day of its period. `valid_from` compares by `period_start` and `valid_to` by `period_end` (so a link valid "to 2025" is current throughout 2025). Sorting uses `(period_start, precision)` with less precise dates first.

## D-010 — Target is many users; keep the planned multi-user infrastructure

**Status:** accepted · **Date:** 2026-10-11 · **Plan:** 2.2, 3.4, A.14

The owner confirmed the service may serve many users. The plan's multi-user infrastructure (per-user bearer tokens, rate limiting, RQ + Redis queues, separate scheduler) is therefore kept as specified rather than simplified to a single-process setup. Storage scales by assigning each user directory to one server (users never share data), with backups to object storage via `git bundle`; distributed file systems (HDFS/MapR) were considered and rejected as a poor fit for many small, frequently updated files.

## D-011 — Privacy and data-governance work deferred

**Status:** accepted · **Date:** 2026-10-11 · **Plan:** A.14

The owner is not prioritising privacy for now: encryption at rest, erasure workflows, and third-party-data handling remain in Phase 14 as planned. Known consequence: git history makes true erasure require history rewriting (`git filter-repo`), so deletion will be more costly to retrofit. Sending company Slack content to external LLM/embedding APIs may still require organisational sign-off before Phase 3 goes live; that is a policy question, not a design one.

## D-012 — Rebuild equivalence, targeted crash tests, early cost tracking

**Status:** accepted · **Date:** 2026-10-11 · **Plan:** 2.6, 1.13, 1.15 (E2E), 3.5, 6 (`llm`), A.14

Three proportionality fixes. (a) `rebuild` must produce *equivalent content* on repeat runs, not byte-identical files: content equality catches every real defect, while byte equality also fails on harmless formatting and on tool metadata (see D-001). D-001's rules (no wall-clock time, sorted output) still apply because they make content comparison straightforward. (b) The Phase 1 crash test injects failures at three defined points in the commit (after temp writes, mid-swap, after swap) instead of 20 random runs: same coverage of the recovery paths, deterministic, cheaper to build. (c) LLM cost is measured from the first LLM call (Phase 3 triage) rather than from Phase 14: every call logs tokens and estimated USD per user, and a per-user daily cap defers bulk work. The cap value is a placeholder until the Phase 3 estimate (Appendix D #2).

## D-013 — Build a rough end-to-end prototype before Phase 1

**Status:** accepted · **Date:** 2026-10-11 · **Plan:** 0, 7

Before building the phases in order, build a short-lived prototype that does the whole job end to end — capture a note, extract facts with the real LLM, confirm, ask a question and get a cited answer — using simple storage, on 30–50 of the owner's real messages. Purpose: test the real unknowns (extraction quality, entity resolution, approval volume) before the foundations are fixed. Lessons are recorded here and fed into the Phase 1–5 specs; prototype code is disposable and lives in `prototype/`, outside the `kb/` package.

Interface: no OpenClaw or chat channels in the prototype (Phase 7 as planned). The prototype runs as a FastAPI app that hosts a REST API and an MCP endpoint (streamable HTTP, FastMCP mounted into FastAPI) sharing the same handlers; the owner uses it through Claude Code as the MCP client (`claude mcp add --transport http`). This mirrors the target architecture (Phase 2 MCP server; Phase 12 REST wrapper over the same handlers).

## D-014 — Version 1 covers both personal and business-data knowledge

**Status:** accepted · **Date:** 2026-10-11 · **Plan:** 1.2, 3.5, A.4, A.11

The owner chose to keep both domains in v1: personal/contacts (person, organization, place, event, group) and business data (table, column, metric, business_rule, process, step). To keep evaluation tractable, quality is measured **per domain**: test cases carry a `domain` tag, the quality runner (A.11) reports metrics separately, and the prototype sample is split roughly evenly between the two (about 25 messages each). Extraction prompts may be specialised per triage `kind` (fact vs rule/sql/process) if the prototype shows a single prompt underperforms on either domain.

## D-015 — Approval policy decided from prototype measurements

**Status:** accepted (deferred decision) · **Date:** 2026-10-11 · **Plan:** 2.5, 6 (`auto_confirm`), A.4

Whether every proposal needs owner approval before it is stored (plan as written) or facts are stored automatically with review-and-undo afterwards (only conflicts and merge candidates wait) will be decided from real numbers. The prototype supports both modes via a config switch and reports, per domain: proposals per message, share that would auto-confirm under the current policy, share needing review, and the reviewer's accept/edit/reject rate. Until decided, Phase 1 builds nothing that assumes either mode: both rely on proposals, provenance and non-destructive retraction, which the plan already has.

---

## Open (from plan Appendix D)

1. Embedding provider and model for v1.
2. Small vs large model per prompt and per-user daily cost budget.
3. Content store for v1 (local path vs S3) and URI scheme.
4. Slack access method (bot token vs connector).
5. ~~Deferred git flush cadence~~ — resolved by D-003.
6. Keyword search engine for Phase 5 (`tantivy` vs `whoosh`).
7. UUIDv7 library choice.
