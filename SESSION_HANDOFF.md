# Session handoff (written 2026-12-02, updated 2026-12-10)

Read this first in a new session. It covers where the work stands, the owner's rules, what is waiting and what comes next.

## Owner's working rules (follow strictly)
- **Plain language.** Explain plainly, one decision at a time, no jargon.
- **Agree before building.** Discuss and get explicit agreement first. The owner was angry when work was built ahead of agreement.
- **Ask in plain text.** Put questions in the reply, never in AskUserQuestion dialogs; the owner rejects them.
- **Understanding questions get answers only.** When the owner asks just to understand ("I don't want to change anything"), answer and propose nothing.
- **Code edits and the server.** No code edits during long runs, and restart the server after any code change.
- **AI work.** No live paid AI calls without approval. AI work goes through MCP only. The server AI workers (D-042, D-048) stay in the code but unused. Never offer CLI or server commands as the user's path.
- **Hosting design.** Design it as a remote hosted service, with AI only as clients.
- **UI redesign** is a KEY later task.
- **Git.** Commit and push only when the owner says so. The repo is private: https://github.com/glenthomas-byte/kb-service.

## Latest (2026-12-10) — pick up here
- **Committed and pushed:** D-058 (secrets never stored) and D-059 (never-store rules), as **93212a4**. The working tree
  is clean. The server is NOT running (laptop restart): start it again with `MemSys/r` when needed.
- Tests at that push: 550 passed plus the 2 known date-bound failures; 16 of 16 browser tests.
- **NOW: privacy item 3 (§2.3, per-user encryption). Discussion only: nothing written in DECISIONS, nothing built.**
  - Owner's instruction: "I want to build it, but I don't want to enable it until I have thoroughly tested the
    platform to death." So it gets built behind an **off switch** (off by default).
  - Proposed approach (the owner has **not yet confirmed** it; ask first). There are **two modes**, chosen per user:
    - **Standard (build now, switched off):**
      - A key service holds the key. This is envelope encryption: a main key in the key service, a data key per
        memory, and the data key stored locked next to the memory and in its backups.
      - Operators can't read content without the key service.
      - Protection against losing data: the key service's deletion delay, a recovery key, and a recovery drill.
      - Key service choices: a local key file for testing, then AWS KMS or Google Cloud KMS adapters (or Vault).
        The key service is just a guarded "lock/unlock this data key" endpoint. The cloud KMS services ARE that
        service, so nothing needs to be built in-house.
    - **Advanced (later, possibly per context):**
      - Only the user holds the key: a passphrase or a device.
      - New messages are locked with the user's public key, so they can arrive while the user is away.
      - Processing and search wait until the user unlocks.
      - A recovery key plus a second device are mandatory. If the user loses everything, the data is gone for good.
    - When to use which: Standard is for most people (losing data would be devastating). Advanced is for people who
      put "nobody else can ever read it" above "never lose it".
  - **Speed (owner asked):**
    - Data is unlocked as it is read and searched in working memory. Encryption is hardware-fast, a few percent.
    - The key is cached for a few minutes, so there is one key-service call per session.
    - Measure with the scale benchmark, switch off vs on, against an agreed limit (e.g. no more than 10% slower)
      before it is ever switched on.
  - **2026-12-12:**
    - The owner agreed the two-mode approach ("ok - that works").
    - The plan is written as **D-060 (PROPOSED)** in DECISIONS.md, with the off switch, how data isn't lost,
      testing before switch-on, and the build steps.
    - **2026-12-14: decision 2 = (a), a locked folder per memory. D-060 APPROVED.** Steps 1 (key layer), 2 (locked folder,
      macOS disk images) and 3 (locked backups, restore, drills) are built, not committed; see D-060 Progress. Step 4 done too
      (all committed except step 4's results: see below). Linux fscrypt moved to step 5.
      **Step 4 results (owner to decide):** reads unchanged; writes +50%, rebuild +21%, restore +88% on macOS disk
      images; the locked image grew to 564 MB against 46 MB plain (needs image compacting). Not switched on.
      Found: Glen's saved counts leave out events, so the restore drill reports a difference (also on plain backups).
    - Once approved, build step by step, switched off, showing each step.
- **After §2.3:** §2.4 erasure from the web, §2.5 company data stance, then §3 sharing (decide).
- Owner's own task still open: the Google client + config.local.yaml, then a real Google sign-in and connecting
  Claude Code.
- **Known gaps** are recorded in DECISIONS:
  - D-058: set_detail values in corrections are not scrubbed.
  - D-059: label conditions can't be tried; rules match phrases only; server connector runs don't report the
    dropped count.
- Making the repo public (answered, nothing to do): it would need the work email and work content cleaned out first.

## Current state
- **Server:** not running since the 2026-12-10 laptop restart. Start it with `MemSys/r` (screen `kb`, 127.0.0.1:8765, local auth, user `glen`).
- **Code:** pushed at commit `93212a4`, and the working tree is clean apart from this handoff update. That push included this whole codebase and the web UI (web/src; web/dist is built by `kb web build`).
- **Not in the repo:**
  - `MemSys/r` and `samples/personal/`: offered to move them in; the owner hasn't answered.
  - `samples/business/`: built from real work content, so it stays local.
- **Glen's memory:**
  - 106 review decisions are open, 103 of them possible duplicates (104 were flagged after the Ibotta join).
  - 310 claims are unconfirmed.
  - 82 inbox messages wait, with 10 triage tasks.
- **Tests:** unit, e2e and web (Playwright, `pytest -m web`), all passing at the last push.

## Built this session (all in DECISIONS.md as built)
- **D-051:** entity .md files removed. The readable page is now built on request (`nodes.page`, `/api/nodes/{id}/page`).
- **Schema:** a `description` field on every entity type (`kb/schema/base_schema.json`, also extension types).
- **Home+ tab** (the default) at `web/src/pages/HomePlusPage.jsx`:
  - a resizable tree with roots Waiting for you, Content (waiting / archived / noise), Knowledge and Answers;
  - Slack shown by channel, then thread;
  - per-type displays in `web/src/components/displays.jsx`;
  - fixing noise ("not noise");
  - an entity view with cards (`kb/services/entry_view.py`, `/api/nodes/{id}/view`); clicking a card reveals that entry in the tree;
  - a context dropdown.
- **D-053: Connectors and /memsync.**
  - The Connectors tab (`SourcesPage.jsx`) and `kb/services/sources.py`.
  - The MCP tools `sources`, `source_change` and `sync`, plus the prompts `/memsync` and `/memstop`.
  - Full history by default; empty sign-in placeholders.
- **D-055/D-056: Contexts.**
  - Walls (top-level contexts) and compartments (one level of sub-context, which can be private).
  - Routing rules (from / to / label / channel / subject / text → context; first match wins).
  - NeedsContext: when the context is unclear, ask the owner and never guess.
  - Contexts are managed in the Connectors tab.
- **Docs:**
  - `ROADMAP.md`: the multi-user roadmap, phased.
  - `REVIEW_MULTI_USER.md`: the critical overview, not phased.
  - README sections on sources and contexts.

## IN PROGRESS: Roadmap item #1, sign-up and access (D-057 APPROVED 2026-12-03; ALL 6 STEPS BUILT (accounts+invites, Google web sign-in, OAuth for AI apps, contexts follow the key, Access page, README guide), uncommitted; next: owner creates Google client + config.local.yaml, then real-Google trial on localhost and connect Claude Code through the sign-in — see DECISIONS D-057 Progress)
**Agreed with the owner:**
- Invite-only, with Google as the only sign-in.
- The Google OAuth client lives under the owner's **personal** Google account.

**My last message** explained the design and asked: "Shall I write it up?" There is no answer yet.

**Next step:** if the owner says yes, append D-057 to DECISIONS.md as *proposed, not built*. Summarise it plainly and get approval before building anything. Contents:
1. **Invite-only.** Invites are sent by email on the web, and only invited addresses that Google confirms get in. The owner is the first account.
2. **Web.** "Sign in with Google", and the browser stays signed in.
3. **The memory runs its own MCP OAuth 2.1 server**, with Google used only to identify the person:
   - discovery metadata, dynamic client registration and PKCE;
   - a consent page with a checkbox per context, so each app gets only the contexts ticked;
   - access tokens last about 1 hour, refresh about 30 days, unless revoked.
4. **Connected apps page:** each app with its contexts and last use, and a Revoke button.
5. **Program keys** (VM worker, scripts) are created and revoked on that page, limited to chosen contexts.
6. **The operator role** is kept separate.
7. **Local mode stays for development.** The new sign-in is switched on by a setting.
8. **Secrets.** The Google client id and secret go in a git-ignored settings file and are never pasted into chat.

The per-app context consent also solves the open question of "which context is an AI session in".

**The owner's own task** (in progress or not started), creating the Google client:
1. At console.cloud.google.com, using the personal account, create a project (e.g. "kb-memory").
2. Set up the OAuth consent screen:
   - External, scopes openid / email / profile;
   - add test users (themselves plus invitees).
3. Create a Web application client with the redirect `http://localhost:8765/auth/google/callback`.

## Roadmap order (ROADMAP.md)
Wave 1 is 0 Processing, 1 Access (current), 2 Privacy and 11 Engineering. Then Ingestion, Review and AI cost; then Sharing and Storage; then Proactive, Quality and the Web app.
- Processing (0) is partly answered by /memsync (D-053), and scheduled runs come later.
- Version control (11.1) is done. CI on GitHub is still to do.

## Open items / todos (not started unless the owner asks)
- **Answer the owner:**
  - "Shall I write up D-057?"
  - The offer to move `MemSys/r` and `samples/personal/` into the repo.
- **Contexts:**
  - Answers branch in Home+ is not filtered by context.
  - Revealing a message (not just an entity) in the tree.
  - Label routing rules don't apply retroactively.
  - `apply_rules` doesn't move entities across walls.
- **Entity view:**
  - header summary;
  - lists are dense;
  - "Needs your look" should collapse.
- **Remaining D-050 decisions.**
- **The owner's review backlog:** the 106 decisions and 310 claims.
- **Processing:** the inbox messages (run /memsync or process_waiting_work via MCP).
- **CI** on GitHub.
- **The UI redesign** (a key later task).

## Key places in the code
- **The app:** `kb/api/` (REST routes, `mcp_bridge.py`, which generates MCP tools from REST operation_ids; HIDDEN_FROM_AI lists the web-only tools; mcp_prompts/).
- **Services:** `kb/services/` (sources, contexts, store, ingest, review, entry_view, messages, read).
- **Contexts:** `kb/contexts.py` (Context.private / parent, wall, compartments, view, NeedsContext).
- **Web:** `web/src/` (App.jsx tabs, pages/HomePlusPage.jsx, pages/SourcesPage.jsx, components/displays.jsx, lib/api.js).
- **Per-user data:** users/<id>/
  - `knowledge/`: entities, contexts.json, sources.json, schema, git history;
  - `content/`: inbox / staged / archive and indexes;
  - `sync.json`.
- **Docs:** DECISIONS.md (D-001 to D-056), PROGRESS.md, ROADMAP.md, REVIEW_MULTI_USER.md, README.md.
