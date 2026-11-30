# kb: critical review for a full multi-user AI memory

**Written:** 2026-11-29 · **Status:** review for discussion; nothing here is approved work. The phased plan for
each item is in ROADMAP.md.

Based on running real Slack (335 threads, #cdm_support) and Gmail (138 emails) through the memory, and on
decisions D-010 to D-052.

## The biggest issue: processing only happens when someone opens an AI session

Because all AI is a client (D-049), nothing gets sorted or turned into facts until a person opens an AI app and
asks for the waiting work to be done. One Slack pull created about 400 tasks; 138 emails added 27 sorting tasks,
with fact-finding still to come. Most users of a hosted service won't do this regularly, so their memory would
quietly stall. Options:
- a scheduled session per user, such as a nightly cloud routine that runs the waiting-work prompt;
- an optional server-side worker per user (D-042 is built but switched off);
- accepting that it's up to each user.

## What's missing, most critical first

1. **Sign-up and access.**
   - Today it's one user on one computer, and keys are made from the command line.
   - A hosted service needs:
     - sign-up and accounts on the web;
     - the sign-in flow that AI apps like claude.ai expect when connecting (OAuth);
     - managing keys from the web.

2. **Privacy between users.**
   - Today privacy is deferred (D-011), encryption is left to the disk, and full erasure is command-line only.
   - With many users, and with work Slack and email in the mix, it needs:
     - per-user encryption, so operators and other users can't read a memory;
     - automatic removal of passwords and keys pasted into messages;
     - "never store" rules, for example HR or health;
     - a stance on company data policy;
     - erasure from the web.

3. **Sharing, decided early.**
   - Today every memory has one owner, but most of what was learned (110 tables, 128 processes, 178 rules) is
     team knowledge. Each colleague would pull and process the same channels again.
   - Needed:
     - team memories next to personal ones;
     - permissions;
     - a clear line between private and shared.
   - This shapes the storage design, so it's worth deciding before scaling.

4. **Data coming in on its own.**
   - Today data arrives only when someone asks an AI app to pull it.
   - Needed:
     - continuous sync: a Slack bot, and Gmail and calendar pushing new items;
     - filters before storing, for newsletters, alerts and bots;
     - more sources: Google Docs, Confluence, PDFs, attachments, Zoom transcripts.

5. **Less to review.**
   - One channel produced 27 possible duplicates and 235 unconfirmed claims, more than anyone will review.
   - Needed:
     - data names matched automatically, so `main.foundational.x` and `foundational.x` never become duplicates;
     - claims that confirm themselves based on how trusted the source is, or how old they are;
     - review ranked by importance, with bulk decisions;
     - a short weekly "things to check" instead of a list of 262.

6. **Cost and speed of the AI work.**
   - Needed:
     - cost and progress per user ("120 of 400 done");
     - cheaper models for sorting and stronger ones for fact-finding;
     - valuable messages done first;
     - re-processing in bulk when the instructions improve (today it's one message at a time).

7. **Storage that grows.**
   - Today everything is files plus change history on one disk, with one server process. The history is already
     18 MB against 1.6 MB of live entries.
   - Needed:
     - cloud storage;
     - limits on how far back the history goes;
     - a proper queue and per-user limits across several servers;
     - an actual trial deployment (the deployment files exist but have never been run).

8. **Proactive use.**
   - Today the memory only answers when asked.
   - Needed:
     - weekly digests ("what changed in #cdm_support");
     - upcoming dates and reminders;
     - alerts when an important fact changes;
     - a morning brief.

9. **Answer quality on real data.**
   - The quality tests use made-up data.
   - Needed:
     - a small set of real questions per user;
     - tracking which answers corrections show were wrong.

10. **The web app.**
    - Entity cards (the agreed next step).
    - Search inside Home+.
    - A map view of an entry's connections.
    - A settings page: timezone, accounts, contexts, keys, sources.
    - Phone layout, a Timeline branch, and onboarding for new users.

11. **Engineering basics.**
    - The project itself isn't committed to git yet.
    - Needed:
      - automatic test runs on every change;
      - upgrades that roll out safely across many users;
      - request limits set by kind of caller (120 a minute is tight for the web app).

## Already strong, worth keeping
- Every fact keeps its evidence, source, dates and confidence.
- Undo and full history.
- Review only by exception.
- Work and personal kept apart.
- Search indexes that can be rebuilt.
- A small set of tools for AI apps.
- AI work handed out as tasks the memory checks.
- Browsing in Home+.

## Suggested order
1. Decide items 1–3 (access, privacy, sharing) together, since they set the hosting design.
2. Then settle the processing question at the top.
3. Then items 4–6, so the memory runs without effort.
4. The rest as usage grows.
