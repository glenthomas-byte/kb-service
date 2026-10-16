> **RETIRED (2026-10-16).** Replaced by the real system in `kb/` (port 8765). Kept for reference.

# kb-proto — rough end-to-end prototype (D-013)

Disposable. Exists to measure extraction quality, entity resolution and approval volume on real
samples before Phase 1 is built. Not the `kb/` package; none of this code is meant to survive.

## What it does
capture text → triage (gpt-oss-20b) → extract entities/links/invalidations/encounters in one call
(gpt-oss-120b) → proposal with flags → applied immediately (`KB_PROTO_MODE=auto`, default) or held
(`approve`) → review via accept / edit / reject / merge → ask questions with cited sources, answered from facts plus
keyword/vector search over the original messages with local re-ranking (`source_search.py`, D-016).

Deliberate simplifications vs the plan: one JSON file per user (no per-node files, git, tiers on
disk), links stored once, short ids instead of UUIDv7, no summary regeneration (entity "cards"
are built from attributes + links), no decompose step in retrieval, local embeddings (bge-small).
Schema = plan §1.2 plus `related_to`, `lives_in`, `located_in`, `attended`, `replaced_by`
(personal-domain gaps found while building).

## Setup
```
python3.12 -m venv .venv && .venv/bin/pip install -r requirements.txt
# ../.env must contain GROQ_API_KEY=...
```

## Run the samples (resumable; ~1 h on Groq free tier)
```
.venv/bin/python run_samples.py --reset        # all 54 samples, in received-date order
.venv/bin/python report.py                     # measurements
```

## Run it
```
./run.sh          # FastAPI :8765 (REST /api + MCP /mcp), web UI :5190 (logs in logs/)
./run.sh stop
```
- **One FastAPI app** (`server.py`) is the only thing that touches the store. REST endpoints under `/api`
  (interactive docs at http://127.0.0.1:8765/docs).
- **MCP at `/mcp` on the same app** (`mcp_bridge.py`): every `/api` endpoint is published as an MCP tool —
  tool name = the endpoint's `operation_id`, description = its summary + docstring, inputs = its path, query and
  body fields. Calls are dispatched in-process to the endpoint, so adding an endpoint adds a tool.
  Add to Claude Code: `claude mcp add --transport http kb-proto http://127.0.0.1:8765/mcp`
- **Asking (D-017)**: every question is broken down into a `QueryPlan` (`query_plan.py`): mentions with type guesses,
  what is asked, constraints (period, message dates, as-of, status, sources, domain), answer shape. Routes:
  `ask` (server breaks it down — `prompts/decompose.md`, small model), `ask_structured` (you supply the plan),
  `retrieve` (you supply the plan; returns matched things, filtered facts, encounters and passages with source ids —
  no server LLM), `query_schema` (format, vocabulary, examples). Retrieval stages in `retrieve.py`:
  understand → resolve (name index, type-preferred) → gather facts (relation/period/status filters) → search messages
  (source/domain/date filters) → build prompt → write answer → check & retry.
- **Tracing** (`kbtrace.py`): every ask and capture records the exact path — each component queried
  (entity_match, entity_vectors, graph, keyword_index, passage_vectors, fusion, reranker, llm, store, pipeline),
  its inputs, what it returned (entities, scores, passages, full prompts and responses), notes (thresholds, retries,
  fallbacks) and timing, plus which channel it came from (web-ws, web-rest, rest, mcp). Saved in
  `data/glen/traces/`; `GET /api/traces`, `GET /api/traces/{id}` (also MCP tools `recent_traces`, `get_trace`).
- **WebSocket** `/ws`: runs ask/capture and streams trace steps as they happen; `subscribe` gives a live feed of
  every traced request from any channel.
- **Web UI** (`../web`: Vite + React in JSX only, shadcn/ui components, zustand store `src/store/kb.js`, Tailwind; proxies /api to :8765): Ask and Capture (with the live path taken),
  Review (accept / accept with removals / reject), Duplicates (merge / different), Browse (things, facts incl. ended
  and never-true, encounters, original messages), Traces (live list of every request's path), Stats.

## Data
`data/` (git-ignored) holds the store, vectors and `usage.jsonl` (tokens per call).
It contains Slack-derived content — do not commit it.
