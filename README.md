# kb-service

Per-user personal knowledge base: a temporal knowledge graph (`knowledge/`, git-versioned) and a store of every raw
message (`content/`, append-only), served over REST, MCP and WebSocket. Design: `KB_IMPLEMENTATION_PLAN.md`;
decisions and deviations: `DECISIONS.md`; build status: `PROGRESS.md`. `prototype/` is the throwaway prototype
(D-013); `web/` is the web app (Phase 11).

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

## Server (Phase 2)
```
kb serve                         # http://127.0.0.1:8765 — REST /api (docs at /docs), MCP /mcp
kb serve --stdio --user <user>   # MCP over stdio for a local client
```
Connect Claude Code (local mode, no token):
```
claude mcp add --transport http kb http://127.0.0.1:8765/mcp
# or, without a running server:
claude mcp add kb -- <repo>/.venv/bin/kb serve --stdio --user <user>
```
Every `/api` endpoint is also an MCP tool (same name as its `operation_id`), except those AI apps get in
consolidated form (D-050, `mcp_bridge.HIDDEN_FROM_AI`): `ask_memory` for questions (with a breakdown; words only
are sent back), `store` for bringing data in (kind: message, calendar_event, transcript, contact) and `correct`
with the changes. The web pages and REST keep every endpoint.

Sources and syncing (D-053): the owner lists what to pull (Slack channels, Gmail, calendars, or anything else in
plain words) on the web's Connectors tab or through `source_change`. Typing `/memsync` in a connected AI app pulls
every source until nothing new is left (with the app's own connections), then processes what was pulled;
`/memstop` or the web's Stop button stops it after the task in hand. `/process_waiting_work` still does only the
waiting tasks.

Contexts (D-055, D-056): the owner's walls (Home, a job) with one level of compartments (Home › Divorce), any of
them private (left out unless named). Each connector files into its context, and its routing rules (from, to,
label, channel, subject or text words → a context or compartment; first match wins) send single items elsewhere.
Nothing is filed without a known context: the memory sends the call back to ask.

Token mode (`auth.mode: token`, for remote or multiple users):
```
kb tokens create <user> --label "claude-code"     # printed once; only its hash is stored
claude mcp add --transport http kb https://<host>/mcp --header "Authorization: Bearer <token>"
kb tokens list | kb tokens revoke <prefix>
```

## Messages coming in (Phase 3)
Every message — a typed note (`capture`), a batch (`ingest_batch`), Slack, a file — takes one path: stored in
`content/inbox/`, indexed at once (words, meaning, who is involved), then sorted by the caller's AI as a `triage`
task (kept → `staged/`, junk → `archive/…/noise/`). A typed note's task comes back in the reply; batches wait for
`next_tasks`. `kb serve` sweeps every user every 15 minutes (`--no-scheduler` to turn off).
```
kb ingest status <user>                     # what is waiting
kb sweep <user>                             # run the sweep once
kb ingest file <user> <file.jsonl>          # store JSON-lines items
kb connectors run <user> file --scope x.jsonl   # pull from imports/<user>/x.jsonl, resuming where it stopped
```
Slack (D-028): ask Claude Code to read a channel with its Slack tools and `store` the messages (kind message,
source slack, channel, id = ts, thread); where to resume is in `ingest_status` → `cursors["slack:<channel_id>"]`. Search raw messages with
`search_messages` (words + meaning, optionally only those involving one entry), read one with `get_source`.

**Secrets are never stored (D-058).** Before a message is saved, code (no AI) replaces keys and passwords with a
marker such as `[secret removed: API key]`; the original is never written (message, search index, history,
backups), so there is no undo. Always removed: known services' API keys and tokens, private key blocks, sign-in
tokens (JWTs), passwords inside web addresses, card numbers that pass the checksum. Removed only when labelled:
"password:", "pwd =", "passcode", "api key:", "secret:", "token:"… Phone numbers, emails, addresses and birthdays
are kept. The `store` reply says how many were removed (`secrets_removed`, and a note); the message page and Home+
show "secrets removed: N". Messages stored before D-058 are left as they are. Rules: `kb/ingest/scrub.py`.

**Never-store rules (D-059).** The owner's rules for messages that are dropped at the doorway, before anything is
saved; only a count per rule and the date it last matched are kept.
- **Matching (code only):** the routing-rule conditions — from, to, Gmail label, Slack channel, subject, text.
  Phrases match whole, ignoring capitals; any value of a condition counts; all the conditions given must hold.
- **Levels:** Everywhere (every context, new ones too), a context (with its compartments) or one compartment. A
  message is checked against its own context, the wall above it and Everywhere, after its context is worked out
  and before secrets are removed and it is saved.
- **Managed by the owner on the web:** the "Never store" section of the Connectors tab. Every rule needs a level
  chosen by the owner. "Try it" shows how many stored messages a rule would have caught (reads only). Starter lists
  (Health, HR, Legal, Money) are offered, off until switched on.
- **AI apps can only suggest:** the `suggest_never_store` tool (a name, a level, conditions; the app asks the owner
  where if unsure). The suggestion waits in the review list; the owner accepts it (changing its level or
  conditions if they like) or says no. Apps cannot list, change or decide rules.
- Replies say what was dropped (`not_stored`, and a note "1 message not stored: never-store rule 'HR' matched").
  Messages stored before a rule are left as they are.
- Rules: `knowledge/never_store.json` (in history); counts: `never_store_counts.json` (state only).

## Evaluation (plan 2.10)
`tests/mcp/evaluation.xml` — 10 questions answerable only by combining tools; `tests/e2e/test_evaluation.py` checks
the answers are reachable. To test a real agent (uses your Claude account):
```
.venv/bin/python scripts/run_mcp_eval.py          # pass mark 9/10
```

## Running
`kb serve` on port 8765 (logs in `logs/server.log` when started in the background). The prototype (`prototype/`)
is retired; its data stays in `prototype/data/` for reference.

## Working the AI tasks (D-048: built, not used — AI work goes through MCP)
Sorting messages, finding facts and checking duplicates are AI tasks waiting on a list. Work the list with any AI,
the loop in code:
```
kb tasks work glen --provider claude-code --now --until-empty   # Claude Code (your Claude login), until done
kb tasks work glen --provider local --now --until-empty         # a local model (llm_tasks.local.base_url)
kb tasks consistency --provider claude-code --messages 20 --runs 3   # how consistent an AI is (samples only)
```
Providers: claude-code, anthropic, groq, openai, local; at most `llm_tasks.daily_calls` calls per user per day.

## Web app (Phase 11)
Open **http://127.0.0.1:8765/** while `kb serve` runs. **Home** first: the incoming data stage by stage (what is
stored, waiting for your AI, waiting for you, in memory) and every question asked, newest first — open one to see
how it was searched (context, names matched, facts, word and meaning hits, re-rank, answer; D-047). On this
computer the header picks whose memory to show. Then To review (possible duplicates, new vocabulary, "never
true", unconfirmed claims by thread), Memory and each entry (with quick fixes, each undoable), Timeline, Messages
(search, write a note), Answers (citations, path taken), Activity (live requests), Status. It has no AI of its own:
asking questions stays with your AI (D-037 item 1). In token mode it asks for a token once (`kb tokens create`).
```
kb web build                  # needs Node: builds web/ into web/dist (restart kb serve after the first build)
cd web && npm run dev         # while changing the pages: http://127.0.0.1:5190, proxied to :8765
.venv/bin/pip install -e ".[web-test]" && .venv/bin/playwright install chromium   # once
.venv/bin/python -m pytest -m web     # browser tests (D-037 item 5), not part of the default run
```

## Scale benchmark (Phase 13)
A synthetic lifelog user grown through the real write and read paths (no AI), measured at chosen sizes. Resumable:
progress is saved every 100 messages, so it can run in sessions and be stopped at any time (Ctrl-C).
```
caffeinate -i .venv/bin/kb bench --to 10000 --fresh     # session 1: start from nothing, measure at 10k
caffeinate -i .venv/bin/kb bench --to 30000             # later sessions carry on: 30k, 50k, 75k, 100k
```
Data in `bench/data/` (not in git; delete it to free the space); reports in `bench/reports/`.
A laptop on battery with the lid closed sleeps even under `caffeinate`: run it plugged in with the lid open
(`caffeinate -ims`). To keep editing code while it runs, run it from a separate worktree
(`git worktree add --detach ../kb-bench-run`, `ln -s $PWD/bench/data ../kb-bench-run/bench/data`, then
`PYTHONPATH=../kb-bench-run .venv/bin/python -m kb.cli.main bench --to N`).

## Removing and erasing (Phase 13)
`delete_node` / `delete_source` (tools, web) take an entry or a message out of memory; `undo_proposal` brings it
back for 14 days. An erasure request goes further and cannot be undone:
```
kb erase <user> --entry <id>      # or --message <id>; asks you to type the user id
kb erase <user> --entry <id> --complete   # also every message about it; pick leftovers from a list
```
It removes it, cuts what is left, rewrites the knowledge history with `git filter-repo` (its names, quotes and
values become "[erased]" in every version), deletes operational files that hold it (AI tasks, material, traces),
deletes every backup and takes a fresh one, and records the erasure (kind, id, when, by — no content) in
`knowledge/erasures.jsonl`. Stop `kb serve` first: old index versions are cleaned, which a running server may be
reading. Messages that mention an erased entry are kept; erase each with `--message`.

## Sign-in and access: Google mode (D-057)
Three modes, set by `auth.mode`:
- `local`: this computer only, no sign-in. This is the default and what the laptop uses.
- `token`: keys made with `kb tokens`.
- `google`: for a hosted memory with invited people.

In Google mode:
- people sign in to the web with Google, and only invited addresses get in;
- AI apps sign themselves in the standard MCP way (OAuth), with the person ticking which contexts each app may use;
- scripts use program keys made on the web's **Access** page.

**1. Make a Google sign-in client (once).**
1. At console.cloud.google.com, with your own Google account, create a project (e.g. `kb-memory`).
2. Set up the OAuth consent screen:
   - External;
   - scopes `openid`, `email` and `profile` only;
   - add yourself and each invitee as test users.
3. Credentials → Create credentials → OAuth client ID → Web application.
   - Authorised redirect URI: `<base_url>/auth/google/callback`, e.g. `http://localhost:8765/auth/google/callback`
     or `https://memory.example.com/auth/google/callback`.

**2. Settings.**
- Copy `config.local.example.yaml` to `config.local.yaml`. It is git-ignored; never commit it or paste its values
  anywhere.
- Fill in:
```yaml
auth:
  mode: google
  base_url: https://memory.example.com      # the address people and apps use; https when hosted
  owner_email: you@gmail.com                # the first owner: always allowed in, also the operator
  owner_user: <your memory's folder name>   # keeps your existing memory (default: auth.local_user)
  session_secret: <long random text>        # python -c "import secrets; print(secrets.token_urlsafe(48))"
  google:
    client_id: <from step 1>
    client_secret: <from step 1>
```
- The same settings can come from the environment instead, e.g. `KB__AUTH__MODE=google`,
  `KB__AUTH__GOOGLE__CLIENT_SECRET=…`. A different local file can be named with `KB_CONFIG_LOCAL`.
- Then restart `kb serve`.
- Cookies are marked Secure when `base_url` is https.
- When hosted, the server must be reached at `base_url` (behind the TLS proxy in `deployment/`). /mcp answers on
  that host and on localhost.

**3. Use it.**
- **Web:** open `base_url` and press "Sign in with Google". You stay signed in for `auth.session_days` (30);
  the button at the top right signs out.
- **Invite people:** on the **Access** page → Invites, as member or owner.
  - No email is sent; tell them the address.
  - Their memory is made at their first sign-in.
  - Withdrawing signs them out and stops their apps at once.
- **Connect an AI app:** give it the address of `/mcp`. The app opens a browser, you sign in, tick its contexts
  (private ones start unticked) and press Allow. For Claude Code:
  ```
  claude mcp add --transport http kb https://memory.example.com/mcp
  ```
  - The app gets its own key, which lasts an hour (`auth.oauth.access_minutes`) and renews quietly. Renewal
    works for `auth.oauth.refresh_days` (30) without use.
  - The Access page lists connected apps. There you can change an app's contexts or disconnect it.
- **What an app may see:** only its ticked contexts. Anything else reads as not there. A context made later is
  not added to existing apps.
  - An app limited to some contexts cannot use the tools that do not follow contexts yet
    (`kb/services/key_reach.py` `LIMITED_REFUSED`: export, feed, traces, sources and sync, context changes,
    deletes, review decisions by id). They work when every context is ticked.
- **Program keys:** Access → Program keys. Each has a name, contexts and an expiry, and is shown once. Send it
  as `Authorization: Bearer …`.
  - A key limited to contexts behaves like an app's key.
  - Keys from `kb tokens create` reach every context, as before.
- **Operators:** the owner from the settings reads /api/admin and /metrics while signed in. An operator key
  (`kb tokens create … --operator`) works too.

**What is kept, and where:** deployment/accounts.json, sessions.json and oauth.json, all git-ignored and
readable by the owner only.
- Web sessions, app keys, codes and client secrets are stored only as fingerprints.
- Google is asked only who the person is (email and name). The memory never sees a Google password, mail or
  calendar.

## Per-user encryption (D-060): built, switched OFF
Each memory can be locked with its own key, so a copied disk, folder or backup can't be read. It's **switched off**
(`encryption.mode: "off"`) until the owner has tested the platform thoroughly. Nothing below changes a memory
unless an operator switches it on.

- **Keys.** Each memory has a data key, stored only locked, in `<users_root>/<user>.keys.json`:
  - once by the **key service**, which is how it opens day to day;
  - once by a **recovery key**, shown once and never stored, so the memory still opens if the key service account
    is lost.
  The key service is `local-file` for testing (a main key in `deployment/keyservice.key`, git-ignored, marked
  "testing only" on Status). AWS KMS and Google Cloud KMS come when the memory is hosted.
- **The locked folder.** On macOS a switched-on memory is an encrypted disk image, `<user>.sparsebundle`, opened at
  its usual folder on first use. Entries, history, messages and search indexes work unchanged. Linux (fscrypt) is
  not built yet. If the key service can't be reached, the memory is "locked" and nothing is written for it; the
  other memories carry on.
- **Backups** of a locked memory are locked too (`*.locked` plus `keys.json`), and restore into a new locked memory
  with a new recovery key. The weekly drill restores the newest one through the key service.
- **Status** has an "Encryption" section: on or off, the key service, whether it's reachable, and when the recovery
  key was made.

The operator's commands, while testing (stop `kb serve` first):
```
kb encryption status <user>
kb encryption on <user>          # needs encryption.mode: standard; prints the recovery key ONCE
kb encryption off <user>         # back to a plain folder; its image and key are deleted
kb encryption drill <user>       # the newest backup restored with the recovery key (asked), compared, removed
kb encryption recover <user>     # open with the recovery key, lock again with the current key service
kb restore <backup> --as <new> --with-recovery-key
kb bench --to 2000 --fresh --locked     # the benchmark with encryption on (its own data: bench/data-locked/)
KB_TEST_ENCRYPTION=on pytest -m "not web"   # the whole suite again, every test memory locked
```

## Running it elsewhere (Phase 13)
Every setting in `config.yaml` can be set from the environment: `KB__<SECTION>__<KEY>=<value>`, e.g.
`KB__AUTH__MODE=token`, `KB__SERVER__HOST=0.0.0.0`, `KB__STORAGE__USERS_ROOT=/data/users`. `GET /ready` says
whether the server can serve (data folder writable, schema, every user's stores; 503 if not) and reports
whether the data is on an encrypted volume. Tokens expire after `auth.token_days` (90):
```
kb tokens list                     # role, last used, expiry
kb tokens rotate <prefix>          # a new token; the old one works one more day
kb tokens create <user> --label x --operator   # reads /api/admin only
```

## Watching it (Phase 13)
`GET /metrics` is Prometheus text (requests, latency, commit times, AI tasks waiting, backlog age, job failures,
disk); alert rules in `deployment/alerts.yml`. `GET /api/admin/users` and the web **Operators** page show every
user's health — counts and ages, never memory content. Both need an operator token in token mode
(`kb tokens create ops --label monitoring --operator`); in local mode this computer can read them.

## Email, calendar, calls, contacts (Phase 8)
Your AI reads them with its own connections and sends them with `store` (kind message with source email,
calendar_event, transcript, contact; positions in `ingest_status` cursors). Over REST: `ingest_email`,
`ingest_calendar`, `ingest_transcript`, `ingest_contacts`. Or drop exports in
`imports/<user>/` and run an importer — it continues where it stopped, 200 records a run:
```
kb connectors run <user> mbox --scope mail.mbox          # email (Gmail Takeout, Apple Mail)
kb connectors run <user> ics --scope calendar.ics        # calendar: entries on the timeline
kb connectors run <user> transcript --scope "2026-10-30 14.05 Launch sync.vtt"   # a call
kb connectors run <user> vcard --scope contacts.vcf      # contacts: import proposals
```
(or the `run_connector` tool; a schedule in `content/connectors.json` lets the sweep continue a long backfill).

## Contexts: personal and each job apart (D-044, D-046)
Each message's context comes from the account it came through. A company address (glen@acme.com) or a Slack
workspace seen for the first time gets a context of its own; anything else (gmail, a calendar, an import file)
goes to personal. New accounts wait in `kb contexts list <user>` (or the `contexts` tool) for your word once.
People are matched and checked for duplicates only within their context; the same person in two contexts is
linked (`same_person`), never merged. Questions cover every context unless you narrow them ("at work at Acme",
"personal only"); a conversation remembers that (the answer's `context_memory`, passed back by your AI app), until
you ask about someone from elsewhere or say "everything". Two answers in a row from one context make it remembered
too; nothing found in it → everything is searched, and the answer says what was searched.
```
kb contexts set <user> acme --name Acme --from 2019 --to 2021 --confirm   # name and dates
kb contexts set <user> acme-corp --join acme              # a second address of the same job
kb contexts set <user> personal --account email:glen@icloud.com           # an account belongs elsewhere
kb contexts set <user> --new --name Globex --domain globex.com            # before importing its mail
kb contexts set <user> acme --archive                     # a past job: out of normal questions
kb connectors run <user> mbox --scope acme.mbox --context acme            # an export filed under a job
```

## Server AI (Phase 12, optional)
By default your own AI does the thinking steps (next_tasks). To let the server do some of them, install
`pip install -e .[server-ai]` (Anthropic) or set `GROQ_API_KEY` (Groq), then in `config.yaml`:
```
llm_tasks:
  server_provider: anthropic          # credentials from the environment (ANTHROPIC_API_KEY or `ant auth login`)
  executors: { triage: [client, server], extract: [client, server] }   # the server helps after 30 min
  daily_budget_usd: 1.00              # per user per day
```
`kb serve` then works every minute; `kb tasks work <user>` runs it once. Spend shows on Operators and /metrics.

## Common knowledge (Phase 14)
When a question is asked, shared rules (`kb/schema/priors.json`, from schema.org and Wikidata) work out facts that
follow from what is stored — lives in Boulder and Boulder is in Colorado → lives in Colorado; Ana is Dev's sister
and Leo her son → Leo is Dev's nephew — and point out the unexpected (two current employers). They come back from
`retrieve` marked **inferred**, are never stored, and an answer citing one says so. `priors_get` lists them;
`priors_set` switches one off.
