# kb: roadmap to a full multi-user AI memory

**Written:** 2026-11-29 · **Status:** proposal for discussion. Every phase is decided with the owner before it is
built (see DECISIONS.md). The overview without phases is in REVIEW_MULTI_USER.md.

Based on running real Slack (335 threads, #cdm_support) and Gmail (138 emails) through the memory, and on
decisions D-010 to D-052.

## Where things stand

**Already strong (keep):**
- Every fact carries its evidence, source message, dates and confidence.
- Full history with undo.
- Review only by exception.
- Personal and work kept apart (contexts).
- Every search index can be rebuilt from the stored data.
- AI apps see a small, job-shaped set of tools (D-050).
- AI work is handed out as tasks whose results the memory checks in code.
- Home+ lets you browse the whole memory.

**The biggest gap:**
- Processing happens only when a person opens an AI session and asks for the waiting work to be done (D-049).
- One Slack pull created about 400 AI tasks.
- Most users of a hosted service will not do this regularly, so their memory would stall.

## Overall order

| Wave | Goal | Components |
|---|---|---|
| 1. Foundations | Safe to host for a few invited users | 0 Processing, 1 Access, 2 Privacy, 11 Engineering |
| 2. Works without effort | Memories fill and stay tidy on their own | 4 Ingestion, 5 Review, 6 AI cost |
| 3. Teams | Shared knowledge, no duplicated work | 3 Sharing, 7 Storage |
| 4. Valuable every day | The memory comes to you | 8 Proactive, 9 Quality, 10 Web app |

Sharing (3) is **decided** in wave 1, because it shapes storage and permissions, but **built** in wave 3.

---

## 0. Processing: who does the AI work, and when

**Problem:** sorting and fact-finding wait for a person to open a session.

**Phase 0.1: decide (owner).** Pick one, or a mix per user:
- (a) **Scheduled client sessions:** a nightly cloud routine per user runs `process_waiting_work` over MCP. This
  keeps AI as a client.
- (b) **Opt-in server worker:** the D-042 executor, per user, with that user's own model key and budget.
- (c) **Manual only:** as today.

**Phase 0.2: build what was chosen.**
- For (a):
  - a "run my waiting work nightly" switch in settings;
  - the routine signs in with the user's token;
  - a run log shows what it did.
- For (b):
  - turn D-042 on per user;
  - add a budget cap and a stop switch.

**Phase 0.3: visibility.**
- Home+ shows: "400 tasks waiting · last processed 2 days ago · next run tonight".
- An alert when work has waited more than N days.

**Done when:** a new message is turned into facts within a day without the owner doing anything.

## 1. Access: sign-up, sign-in, keys

**Status (2026-12-05): built as D-057.**
- Invite-only, Google sign-in.
- The memory signs AI apps in itself (OAuth), with contexts per app.
- An Access page for apps, program keys and invites.
- Waiting for: the owner's Google client and a real-Google trial, then trying Claude Code and claude.ai against a
  hosted address.

**Problem:**
- The memory runs in local mode for one user.
- Keys are made on the command line.
- claude.ai connectors expect OAuth.

**Phase 1.1: accounts.**
- Invite-only sign-up on the web: email link or Google sign-in.
- Each account gets its own memory.
- The operator can disable an account.

**Phase 1.2: OAuth for MCP clients.**
- The OAuth flow that MCP connectors expect (authorise, token, refresh).
- Claude Code and claude.ai connect by URL plus sign-in, with no pasted keys.

**Phase 1.3: keys on the web.**
- A settings page lists connected apps and keys.
- Revoke, rotate, and name each one ("Claude Code, laptop").
- Today's `kb tokens` becomes a fallback for operators.

**Done when:** a new invited user can sign up, connect Claude Code and claude.ai, and see only their own memory,
with no command line.

## 2. Privacy and isolation

**Problem:**
- Privacy was deferred (D-011).
- Encryption is left to the disk (D-038).
- Full erasure is command-line only.
- Work Slack and email hold sensitive content.

**Phase 2.1: secrets never stored.** **Status (2026-12-05): built as D-058.**
- Before a message is stored, code finds and masks passwords, API keys, tokens and card numbers (pattern rules).
- The original is never written.

**Phase 2.2: "never store" rules.** **Status (2026-12-05): built as D-059** (rules per level: Everywhere, a
context, a compartment; AI apps only suggest).
- Per user, by source, channel, sender or topic (e.g. HR, health, legal).
- Matching messages are dropped at `store`, with a count shown.

**Phase 2.3: per-user encryption.** BUILT, switched off, as D-060 (2026-12-14; macOS locked folders; Linux and cloud key services in step 5).
- Each memory is encrypted with its own key, held in a key service; operators cannot read content.
- Backups stay encrypted.

**Phase 2.4: erasure from the web.**
- "Erase this message, entry or everything", confirmed by typing.
- History and backups are rewritten, as `kb erase` does today.
- A receipt is kept.

**Phase 2.5: company data stance.**
- A written policy for work sources: what is allowed, where it is hosted, who can see it.
- A per-context switch: "this context's data may be sent to AI apps".

**Done when:** an operator cannot read a memory, secrets never reach storage, and a user can erase anything from
the web.

## 3. Sharing: team memories

**Problem:**
- Every memory has one owner.
- Most work knowledge (tables, processes, rules) is shared by a team, so each colleague would pull and process
  the same channels again.

**Phase 3.1: decide the model (owner, wave 1).**
- Proposed:
  - each user has a personal memory;
  - teams have shared memories;
  - a work context can be linked to a team memory;
  - questions search both.
- Decide:
  - who can write;
  - how corrections are reviewed;
  - what is never shared (personal context).

**Phase 3.2: team memories.**
- Create a team, invite members, choose roles (owner, editor, reader).
- A team memory is a memory like any other, with its own review list.

**Phase 3.3: routing.**
- Messages from a shared source (e.g. #cdm_support) go to the team memory once, not once per member.
- Personal messages stay personal.

**Phase 3.4: answering across memories.**
- `ask_memory` searches personal plus team memories.
- Answers say which memory each fact came from.
- Permissions are checked per fact.

**Done when:** two colleagues share #cdm_support knowledge that was processed once, and each keeps a private
personal memory.

## 4. Ingestion: data coming in without a person

**Problem:**
- Data comes in only when someone asks an AI app to pull it.
- Email is full of newsletters and alerts.

**Phase 4.1: filters before storing.**
- Built-in rules for bulk mail (list headers, no-reply senders), bots and alert channels.
- The user can add their own.
- Filtered items are counted, not stored.

**Phase 4.2: continuous sync (no AI needed to fetch).**
- Server connectors:
  - a Slack bot key (D-028 option A);
  - Gmail push / history API;
  - Google Calendar sync.
- Each keeps its cursor. Raw messages arrive continuously; AI processing follows (component 0).

**Phase 4.3: documents.**
- Google Docs and Drive, Confluence, PDFs.
- A document becomes a source with sections.
- Changed documents are compared and only the changes are processed.

**Phase 4.4: attachments and calls.**
- Text from attachments.
- Zoom transcripts on a schedule.

**Done when:** a user connects Slack, Gmail and Calendar once, and new items appear daily, with bulk mail kept out.

## 5. Review: less for the owner to do

**Problem:** one channel gave 27 possible duplicates and 235 unconfirmed claims, more than a person will review.

**Phase 5.1: smarter matching.**
- Data names normalised: schema prefixes, quoting and case (`main.foundational.x` = `foundational.x`).
- Matched automatically, never raised as duplicates.

**Phase 5.2: claims that settle themselves.**
- Source trust (an owner's own statement, a bot's table description) and age (no contradiction in 30 days) confirm
  claims in code.
- The rules are visible and adjustable.

**Phase 5.3: ranked, bulk review.**
- Items ranked by how much they matter (busy entries, the owner's own facts, contradictions first).
- "Accept all from this thread / source".

**Phase 5.4: weekly check-in.**
- "5 things worth a look this week" on Home+ and as a digest.
- The rest waits or settles itself.

**Done when:** after a large import, fewer than 20 items need the owner.

## 6. AI work: cost, speed, progress

**Problem:**
- No view of cost or progress.
- One model for everything.
- Re-processing is one message at a time.

**Phase 6.1: progress and cost.**
- Per user: tasks done and waiting, time taken, and tokens and cost reported by the client.
- Shown in Home+ and Status.

**Phase 6.2: model per task kind.**
- Tasks say which model level suits them (sorting: small; fact-finding: strong).
- Clients and the scheduled runner follow the hint.

**Phase 6.3: valuable first.**
- Tasks ordered by value: the owner's notes, then messages mentioning busy entries, then the rest.

**Phase 6.4: bulk re-processing.**
- "Re-find facts for this channel or month with the new instructions".
- Runs as waiting tasks, so nothing is learned twice.

**Done when:** the owner can see what processing costs, and a large import finishes in priority order.

## 7. Storage that grows

**Problem:**
- Files plus history per user on one disk, one server process, an in-memory queue and rate limits.
- The history is already 18 MB against 1.6 MB of live entries.

**Phase 7.1: try the deployment.**
- Run the existing container and TLS files on a VM.
- Restore a backup there.
- Measure.

**Phase 7.2: object storage.**
- Messages and backups go to cloud storage.
- Live entries and indexes stay on fast disk.
- Rebuild from storage is tested.

**Phase 7.3: history kept in check.**
- Pack the history.
- Keep detailed history for N months, then monthly snapshots.
- Undo keeps working within the window.

**Phase 7.4: several servers.**
- Users pinned to servers behind a small directory (D-038 item 5).
- Per-user limits and queues.
- Moving a user between servers.

**Done when:** 100 users run on the hosted setup, with backups restored and timed.

## 8. Proactive use

**Problem:** the memory only answers when asked.

**Phase 8.1: digests.**
- "What changed this week" per context or channel, built from the feed in code.
- Optionally written up by the AI client.

**Phase 8.2: dates and reminders.**
- Upcoming events, deadlines and birthdays from the timeline.
- Shown in Home+ and sent as a digest.

**Phase 8.3: watch an entry.**
- "Tell me when anything about this table changes".
- Alerts on new or ended facts.

**Phase 8.4: morning brief.**
- Calendar plus open threads plus changes, prepared for the AI app to present.

**Done when:** the owner gets a useful weekly digest without asking.

## 9. Answer quality on real data

**Problem:** quality tests use synthetic data.

**Phase 9.1: real question set.**
- Per user, 20–50 real questions with expected answers, collected from Home+ ("mark this answer right or wrong").

**Phase 9.2: track mistakes.**
- Corrections already record what was wrong.
- A monthly report: wrong answers by cause (missing fact, wrong fact, wrong breakdown).

**Phase 9.3: regression runs.**
- The question set is rerun when instructions or models change.
- A drop blocks the change.

**Done when:** every instruction change is checked against real questions.

## 10. Web app

**Problem:**
- Home+ browses.
- Entries need richer pages.
- Settings are scattered or command-line only.

**Phase 10.1: entity cards** (agreed next step). Header, details, connected entries by kind, sources by channel,
timeline, questions that used it, items needing attention.

**Phase 10.2: search and navigation.**
- Search inside Home+.
- A map view of an entry's neighbours.
- A Timeline branch.

**Phase 10.3: settings page.**
- Timezone, accounts and contexts, sources and sync, filters and never-store rules, keys, processing schedule.

**Phase 10.4: onboarding and mobile.**
- A first-run guide (connect sources, connect an AI app).
- A phone layout for Home+ and Review.

**Done when:** a new user can set everything up and explore their memory without help.

## 11. Engineering basics

**Problem:**
- The project is not under version control.
- No automatic test runs.
- Upgrades across many users are untested.

**Phase 11.1: version control and CI.**
- Commit the project.
- Every change runs the unit, end-to-end and browser tests.

**Phase 11.2: upgrades.**
- Versioned migrations applied per user, with a dry run, a backup first, and rollback.

**Phase 11.3: limits by caller.**
- Separate request limits for the web app, AI apps and bulk store (120 a minute is tight for the web app today).

**Phase 11.4: operations.**
- One scheduler per server process for many users.
- Metrics and alerts wired to a real monitor.
- An on-call runbook.

**Done when:** a change goes from commit to the hosted service through tests and a safe upgrade.

---

## First decisions needed from the owner
1. Processing (0.1): scheduled client sessions, opt-in server worker, or manual?
2. Access (1.1): invite-only to start? Google sign-in, email link, or both?
3. Privacy (2.5): which work data may be hosted and sent to AI apps?
4. Sharing (3.1): is the personal-plus-team model the right shape?
