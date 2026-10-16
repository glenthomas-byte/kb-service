# kb-service

Per-user personal knowledge base: a temporal knowledge graph (`knowledge/`, git-versioned) and a store of every raw
message (`content/`, append-only), served over REST, MCP and WebSocket. Design: `KB_IMPLEMENTATION_PLAN.md`;
decisions and deviations: `DECISIONS.md`; build status: `PROGRESS.md`. `prototype/` and `web/` are the throwaway
prototype (D-013).

## Setup
```
python3.12 -m venv .venv
.venv/bin/pip install -e ".[dev,local-embed]"
.venv/bin/python -m pytest -q
```
Configuration: `config.yaml` (override path with `KB_CONFIG`; users folder with `KB_USERS_ROOT`).
Embeddings default to a local model (no key); tests use a deterministic fake.

## Command line (Phase 1)
```
kb init-user <user>                      # knowledge/ + content/, manifests, git
kb find <user> <name> [--type person]    # name index lookup
kb show-node <user> <id> [--md]
kb show-manifest <user> [--content]
kb rebuild <user> [--verify]             # regenerate derived files; repair interrupted writes
kb git-log <user> [-n 20]
kb export <user> <out.bundle>            # knowledge area as a git bundle
kb seed <user> --fixture file.json       # commit a CommitSet (dev helper)
```

## Layout per user (D-019)
```
users/<user>/knowledge/   entities/<type>/<id>.json + .md, events/, runs/, proposals/, answers/, schema.json,
                          manifest.json, feed.jsonl, .git/ ; indexes/ (names, ids, entity vectors, summaries)
users/<user>/content/     inbox/, staged/, archive/YYYY/MM/<channel>/ ; indexes/ (source index, passage and hot
                          vectors; mentions and word index from Phase 3)
```
