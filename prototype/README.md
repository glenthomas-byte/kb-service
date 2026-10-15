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

## Use it from Claude Code
```
.venv/bin/uvicorn server:app --port 8765
claude mcp add --transport http kb-proto http://127.0.0.1:8765/mcp
```
Tools: capture, review_queue, show_proposal, accept, edit, reject, merge, find, get_entity, ask, kb_stats.
REST mirror under /api (capture, ask, review, proposals/{id}, entities/{key}, stats).

## Data
`data/` (git-ignored) holds the store, vectors and `usage.jsonl` (tokens per call).
It contains Slack-derived content — do not commit it.
