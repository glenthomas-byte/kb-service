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

## Phase 3 — Ingestion
- ☐ Sources in `content/` (inbox → staged → archive by channel), source index (D-019)
- ☐ Capture; word index (tantivy) + passage vectors + hot table at arrival
- ☐ Mentions index (D-020); triage as a task (D-022); sweep; Slack puller; tests

## Phase 4 onward
Extraction and review by exception (D-015), retrieval with question breakdown (D-016, D-017), learn from answers
(D-021), server executor — specified in the plan's appendix; detailed specs written before each phase starts.
