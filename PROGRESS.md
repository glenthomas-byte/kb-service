# Build progress

The real system is built in `kb/` from `KB_IMPLEMENTATION_PLAN.md` and `DECISIONS.md`.
`prototype/` is the disposable prototype (D-013) and is not part of the build.

Status: ☐ not started · ◐ in progress · ☑ done (tests passing)

## Phase 1 — Foundations: data model and file store
- ☐ Project setup: `pyproject.toml`, `kb/` package, config loading, ids (UUIDv7), time helpers, logging
- ☐ Data model (`kb/schema/models.py`) and base schema + registry
- ☐ User layout: `knowledge/` and `content/` areas, each with `indexes/` (D-019); init; sharding
- ☐ File primitives: atomic write, append, zstd, per-user lock
- ☐ Nodes: load/save entity JSON + `.md` sidecar, link externalization (D-007)
- ☐ Events and runs: monthly JSONL partitions, partial-date ordering helper (D-009)
- ☐ Name index: `knowledge/indexes/names/<bucket>.json` (D-018)
- ☐ Vectors: Lance wrapper (entity, passage, hot tables), `table_digest`; local embedder + fake embedder
- ☐ Feed, git (knowledge/ only), manifest(s)
- ☐ Commit: `CommitSet` → one write path (lock, truth, derived, manifest, feed, git)
- ☐ Rebuild: every derived file from truth, equivalent on repeat runs (D-012)
- ☐ CLI: `kb init / show / find / rebuild / log …`
- ☐ Tests: unit + Phase 1 acceptance checklist + three crash tests (D-012)

## Phase 2 — API server and AI tasks
- ☐ Service layer (`kb/services`) — the only pipeline logic
- ☐ FastAPI app: REST `/api`, MCP `/mcp` (bridge), WebSocket `/ws`, tracing (D-023)
- ☐ LLM task model, queue with leases, client executor (`next_tasks` / `submit_task`, inline tasks) (D-022)
- ☐ Read tools live; write tools wired to `commit`; tests

## Phase 3 — Ingestion
- ☐ Sources in `content/` (inbox → staged → archive by channel), source index (D-019)
- ☐ Capture; word index (tantivy) + passage vectors + hot table at arrival
- ☐ Mentions index (D-020); triage as a task (D-022); sweep; Slack puller; tests

## Phase 4 onward
Extraction and review by exception (D-015), retrieval with question breakdown (D-016, D-017), learn from answers
(D-021), server executor — specified in the plan's appendix; detailed specs written before each phase starts.
