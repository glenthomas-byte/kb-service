"""kb command line (plan 1.14). Every capability is reachable here before any UI (convention 11)."""
import json
import re
import sys
from pathlib import Path

import typer

from kb import timeutil
from kb.embed.base import get_embedder

app = typer.Typer(no_args_is_help=True, add_completion=False, help="Personal knowledge base service")
EmbedOpt = typer.Option(None, "--embedder", help="embedding provider: local | fake (default from config.yaml)")


def _emb(provider):
    return get_embedder(provider)


@app.command("init-user")
def init_user(user_id: str, embedder: str = EmbedOpt):
    """Create a user's knowledge/ and content/ areas, manifests and git repository."""
    from kb.store.users import UserExists, init_user as _init
    from pydantic import ValidationError
    try:
        m = _init(user_id, embedder=_emb(embedder))
    except UserExists:
        typer.echo(f"user {user_id} already exists", err=True)
        raise typer.Exit(1)
    except ValidationError:
        typer.echo(f"invalid user id {user_id!r}: use lowercase letters, digits, '-' or '_' (max 64)", err=True)
        raise typer.Exit(1)
    typer.echo(f"created {user_id} (schema {m.schema_version}, embeddings {m.embedding_model}/{m.embedding_dimensions})")


@app.command("show-node")
def show_node(user_id: str, node_id: str, md: bool = typer.Option(False, "--md", help="print the readable page")):
    from kb.schema.models import dump
    from kb.store import nodes
    from kb.store.layout import KnowledgePaths
    kp = KnowledgePaths.for_user(user_id)
    e = nodes.load_node(kp, node_id)
    if md:
        typer.echo(nodes.page(kp, e))
    else:
        typer.echo(json.dumps(dump(e), indent=2, sort_keys=True, ensure_ascii=False))


@app.command("find")
def find(user_id: str, name: str, type_: str = typer.Option(None, "--type")):
    """Find entities by name or alias (name index, D-018)."""
    from kb.store import manifest, names, nodes
    from kb.store.layout import KnowledgePaths
    kp = KnowledgePaths.for_user(user_id)
    split = manifest.load(kp).split_name_buckets
    for eid, score, method in names.find_by_name(kp, name, type_, split):
        e = nodes.load_node(kp, eid, follow_merges=False)
        typer.echo(f"{score:6.1f}  {method:7}  {e.type:14} {e.name}  [{e.id}]")


@app.command("show-manifest")
def show_manifest(user_id: str, content: bool = typer.Option(False, "--content", help="the content manifest")):
    from kb.content.layout import ContentPaths
    from kb.store.layout import KnowledgePaths
    p = ContentPaths.for_user(user_id).manifest if content else KnowledgePaths.for_user(user_id).manifest
    typer.echo(p.read_text())


@app.command("rebuild")
def rebuild(user_id: str, verify: bool = typer.Option(False, "--verify", help="repair and report only"),
            embedder: str = EmbedOpt):
    """Regenerate every derived file from truth (both areas); repair interrupted writes."""
    from kb.store.rebuild import rebuild as _rebuild
    r = _rebuild(user_id, embedder=_emb(embedder), verify_only=verify)
    typer.echo(r.model_dump_json(indent=2))
    if r.invalid:
        raise typer.Exit(2)


@app.command("git-log")
def git_log(user_id: str, n: int = typer.Option(20, "-n")):
    from kb.store import git
    from kb.store.layout import KnowledgePaths
    for c in git.log(KnowledgePaths.for_user(user_id).root, n):
        typer.echo(f"{c['sha'][:10]}  {c['date']}  {c['message']}")


@app.command("export")
def export(user_id: str, out: Path):
    """git bundle of the knowledge area (content is copied separately; it is not in git, D-019)."""
    from kb.store import git
    from kb.store.layout import KnowledgePaths
    typer.echo(git.bundle(KnowledgePaths.for_user(user_id).root, out))


@app.command("seed")
def seed(user_id: str, fixture: Path = typer.Option(..., "--fixture"), embedder: str = EmbedOpt):
    """Dev helper: commit a fixture CommitSet (JSON)."""
    from kb.store.commit import CommitSet, commit
    cs = CommitSet.model_validate({**json.loads(fixture.read_text()), "user_id": user_id})
    r = commit(cs, embedder=_emb(embedder))
    typer.echo(f"committed {r.sha} ({len(r.written_paths)} files)")


@app.command("serve")
def serve(host: str = typer.Option(None, help="default server.host (127.0.0.1)"),
          port: int = typer.Option(None, help="default server.port (8765)"), embedder: str = EmbedOpt,
          stdio: bool = typer.Option(False, "--stdio", help="MCP over stdin/stdout (local mode)"),
          user: str = typer.Option(None, "--user", help="user for --stdio (default auth.local_user)"),
          no_scheduler: bool = typer.Option(False, "--no-scheduler", help="do not run the sweep on a timer")):
    """Run the server: REST /api, MCP /mcp, WebSocket /ws (D-023); or MCP over stdio for a local client."""
    import os
    from kb.services import context
    if embedder:
        context.set_embedder(_emb(embedder))
    if stdio:
        import anyio
        from mcp.server.stdio import stdio_server
        from kb.api.app import create_app
        from kb.api.mcp_bridge import INSTRUCTIONS, make_server
        if user:
            os.environ["KB_LOCAL_USER"] = user
        os.environ["KB_AUTH_MODE"] = "local"
        server = make_server(create_app(), instructions=INSTRUCTIONS)

        async def run():
            async with stdio_server() as (r, w):
                await server.run(r, w, server.create_initialization_options())
        anyio.run(run)
        return
    import uvicorn
    os.environ["KB_SCHEDULER"] = "0" if no_scheduler else "1"
    from kb import config
    uvicorn.run("kb.api.app:app", host=host or config.get("server", "host", default="127.0.0.1"),
                port=port or int(config.get("server", "port", default=8765)), log_level="info",
                timeout_graceful_shutdown=int(config.get("server", "shutdown_seconds", default=30)))


@app.command("sweep")
def sweep_cmd(user_id: str, embedder: str = EmbedOpt):
    """Run the sweep once for a user: leases, merges in the mentions index, missing triage tasks, untriaged
    policy, pruning; prints what it did."""
    from kb.jobs.sweep import sweep
    from kb.services import context
    if embedder:
        context.set_embedder(_emb(embedder))
    print(sweep(user_id, channel="cli").model_dump_json(indent=2))


ingest_app = typer.Typer(no_args_is_help=True, help="Messages coming in")
app.add_typer(ingest_app, name="ingest")


@ingest_app.command("status")
def ingest_status_cmd(user_id: str):
    """Messages per stage, sorting tasks waiting, oldest ages, connector positions, last sweep."""
    from kb.services.messages import ingest_status
    print(ingest_status(user_id).model_dump_json(indent=2))


@ingest_app.command("file")
def ingest_file_cmd(user_id: str, path: Path, channel: str = typer.Option(None, help="set every item's channel"),
                    embedder: str = EmbedOpt):
    """Store a JSON-lines file of items ({channel, text, received_at, external_id, author, …} per line)."""
    from kb.ingest.raw import RawItem
    from kb.services import context
    from kb.services.ingest import MAX_BATCH, ingest
    if embedder:
        context.set_embedder(_emb(embedder))
    items = []
    for n, line in enumerate(path.read_text().splitlines(), 1):
        if line.strip():
            d = json.loads(line)
            if channel:
                d["channel"] = channel
            items.append(RawItem.model_validate(d))
    stored = dup = waiting = 0
    for i in range(0, len(items), MAX_BATCH):
        o = ingest(user_id, items[i:i + MAX_BATCH], interactive=False, by="import")
        stored, dup, waiting = stored + o.stored, dup + o.duplicates, waiting + o.triage_tasks_waiting
    print(json.dumps({"items": len(items), "stored": stored, "duplicates": dup, "triage_tasks_waiting": waiting}))


@app.command("reextract")
def reextract_cmd(user_id: str, source_id: str):
    """Create a new extract task for a message (your AI picks it up with next_tasks)."""
    from kb.extract import direct
    t = direct.reextract(user_id, source_id)
    from kb.tasks import queue
    queue.release(user_id, t.id)                      # from the command line: leave it waiting for a client
    print(json.dumps({"task_id": t.id, "status": "waiting"}))


@app.command("undo")
def undo_cmd(user_id: str, proposal_id: str):
    """Undo everything one stored extraction added."""
    from kb.services.review import undo_proposal
    print(undo_proposal(user_id, proposal_id).model_dump_json(indent=2))


@app.command("corrections")
def corrections_cmd(user_id: str, limit: int = typer.Option(20)):
    """Recent corrections: what the owner said, what changed, whether it was undone."""
    from kb.services.context import ctx
    from kb.services.review import _all_proposals
    ps = [p for p in _all_proposals(ctx(user_id)) if p.kind == "correction"][-limit:]
    for p in reversed(ps):
        o = p.outcome or {}
        print(json.dumps({"id": p.id, "at": p.created_at.isoformat(), "status": p.status,
                          "said": (p.edits or {}).get("text"), "added": len(o.get("created_link_ids", [])),
                          "ended": len(o.get("closed_link_ids", [])), "withdrawn": len(o.get("retracted_link_ids", [])),
                          "details": len(o.get("replaced_attributes", [])) + len(o.get("added_attributes", {})),
                          "redated": len(o.get("redated", []))}, ensure_ascii=False))


jobs_app = typer.Typer(no_args_is_help=True, help="Background jobs (reminders, suggestions, close-out, backups)")
app.add_typer(jobs_app, name="jobs")


@jobs_app.command("run")
def jobs_run_cmd(user_id: str, name: str):
    """Run one job now."""
    from kb.jobs import registry
    print(registry.run(user_id, name))


@jobs_app.command("status")
def jobs_status_cmd(user_id: str):
    """Every job: how often, last run, next due, last outcome."""
    from kb.jobs import registry
    print(json.dumps(registry.status(user_id), indent=2))


contexts_app = typer.Typer(no_args_is_help=True, help="Contexts: personal and each job kept apart (D-044)")
app.add_typer(contexts_app, name="contexts")


@contexts_app.command("list")
def contexts_list_cmd(user_id: str):
    """Every context with its accounts and domains, and the new accounts waiting for your word."""
    from kb.services.contexts import list_contexts
    print(list_contexts(user_id).model_dump_json(indent=2, by_alias=True))


@contexts_app.command("set")
def contexts_set_cmd(user_id: str, context: str = typer.Argument(None, help="its id (leave out with --new)"),
                     new: bool = typer.Option(False, "--new", help="add a context"),
                     name: str = typer.Option(None, "--name"),
                     confirm: bool = typer.Option(False, "--confirm", help="it is right as it is"),
                     join: str = typer.Option(None, "--join", help="it is part of this other context"),
                     account: list[str] = typer.Option([], "--account", help="move this account to it, "
                                                                            "e.g. email:glen@acme.com"),
                     domain: list[str] = typer.Option([], "--domain", help="an email domain of it, e.g. acme.com"),
                     from_: str = typer.Option(None, "--from", help="when it began, e.g. 2019"),
                     to: str = typer.Option(None, "--to", help="when it ended"),
                     archive: bool = typer.Option(None, "--archive/--unarchive",
                                                  help="leave it out of normal questions, or bring it back")):
    """Add or change a context."""
    from kb.services.contexts import change_context
    from kb.services.errors import KbError
    try:
        out = change_context(user_id, context, new=new, name=name, confirm=confirm or None, archived=archive,
                             accounts=account, domains=domain, from_=from_, to=to, join=join)
    except KbError as e:
        print(f"error: {e}", file=sys.stderr)
        raise typer.Exit(1)
    print(out.model_dump_json(indent=2, by_alias=True))


@app.command("erase")
def erase_cmd(user_id: str, entry: str = typer.Option(None, "--entry", help="an entry id"),
              message: str = typer.Option(None, "--message", help="a message (source) id"),
              complete: bool = typer.Option(False, "--complete", help="also erase every message that mentions the "
                                            "entry, and pick what else may point to it"),
              embedder: str = EmbedOpt):
    """Erase an entry or a message for good (an erasure request): out of memory, the history and the backups.
    Cannot be undone; asks you to type the user id. Stop kb serve first (old index versions are cleaned)."""
    from kb.services import context
    from kb.services.erase import erase, preview
    from kb.services.errors import KbError
    context.set_embedder(_emb(embedder))
    try:
        p = preview(user_id, entry=entry, message=message, complete=complete)
    except KbError as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(1)
    what = f'entry "{p.target}"' if entry else f"message {message}"
    picked = []
    if complete:
        typer.echo(f"{len(p.messages)} message(s) mention {what} and will be erased whole:")
        for m in p.messages[:10]:
            typer.echo(f"  {(m['received_at'] or '')[:10]} {m['channel']:7s} {m['first_line'][:80]}")
        if len(p.messages) > 10:
            typer.echo(f"  … and {len(p.messages) - 10} more")
        if p.leftovers:
            typer.echo(f"\n{len(p.leftovers)} possible leftover(s) (short nicknames, its values, text near them):")
            for x in p.leftovers:
                typer.echo(f"  {x.n:3d}. {x.label:32s} {x.excerpt[:110]}")
            ans = typer.prompt("Erase which? all / none / numbers like 1,3", default="all").strip().lower()
            if ans == "all":
                picked = p.leftovers
            elif ans not in ("none", ""):
                want = {int(n) for n in re.findall(r"\d+", ans)}
                picked = [x for x in p.leftovers if x.n in want]
        else:
            typer.echo("No other leftovers found.")
    typer.echo(f"\nThis erases {what}{' and everything above' if complete else ''} from {user_id}'s memory and its "
               "whole history. It cannot be undone.")
    if p.backups:
        typer.echo(f"It removes all {p.backups} backup(s) (the oldest from {p.oldest_backup}) and takes a fresh one.")
    for o in p.outside:
        typer.echo(f"Not reachable from here — clear it yourself: {o}")
    if typer.prompt("Type the user id to go ahead") != user_id:
        typer.echo("not erased", err=True)
        raise typer.Exit(1)
    try:
        out = erase(user_id, entry=entry, message=message, complete=complete, leftovers=picked)
    except KbError as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(1)
    typer.echo(out.model_dump_json(indent=2))


@app.command("backup")
def backup_cmd(user_id: str):
    """Back up one user now (the daily job does this automatically)."""
    from kb.jobs.backup import backup
    print(json.dumps(backup(user_id), indent=2))


encryption_app = typer.Typer(no_args_is_help=True, help="Per-user encryption (D-060): the operator's, while testing")
app.add_typer(encryption_app, name="encryption")


@encryption_app.command("status")
def encryption_status(user_id: str):
    """Is this memory locked with its own key, and can its key service be reached."""
    from kb.crypt import datakeys, lockedfolder
    print(json.dumps({**datakeys.status(user_id), "locked_folder": lockedfolder.state(user_id)}, indent=2))


@encryption_app.command("on")
def encryption_on(user_id: str):
    """Move a memory into its locked folder (server stopped; needs encryption.mode: standard). Prints the recovery
    key once."""
    from kb.crypt import lockedfolder
    recovery = lockedfolder.switch_on(user_id)
    typer.echo(f"{user_id} is now locked with its own key.\n\nRecovery key (shown once, never stored; print it or "
               f"save it somewhere safe):\n\n    {recovery}\n")


@encryption_app.command("off")
def encryption_off(user_id: str):
    """Move a locked memory back to a plain folder (server stopped)."""
    from kb.crypt import lockedfolder
    lockedfolder.switch_off(user_id)
    typer.echo(f"{user_id} is a plain folder again; its image and data key are deleted.")


@encryption_app.command("recover")
def encryption_recover(user_id: str):
    """Open a memory with its recovery key and lock its key again with the key service in use now."""
    from kb.crypt import datakeys
    datakeys.recover(user_id, typer.prompt("Recovery key", hide_input=True))
    typer.echo(f"{user_id} opened with its recovery key and locked again by the current key service.")


@encryption_app.command("drill")
def encryption_drill(user_id: str):
    """The owner's recovery drill: the newest backup restored with the recovery key into a scratch memory, compared,
    then removed. (The weekly drill does the same through the key service.)"""
    from kb.jobs.backup import restore_check
    typer.echo(restore_check(user_id, recovery_key=typer.prompt("Recovery key", hide_input=True)))


@encryption_app.command("close")
def encryption_close(user_id: str):
    """Close a locked memory's folder now (it opens again on next use)."""
    from kb.crypt import lockedfolder
    lockedfolder.close(user_id)
    typer.echo(f"{user_id} closed.")


@app.command("restore")
def restore_cmd(backup_dir: str, as_user: str = typer.Option(..., "--as", help="the new user id"),
                embedder: str = EmbedOpt,
                with_recovery_key: bool = typer.Option(False, "--with-recovery-key",
                                                       help="a locked backup: open it with its recovery key (asked)")):
    """A new user from a backup folder: history, messages and every index rebuilt; checked against the backup.
    A locked backup (D-060) restores into a new locked memory; its new recovery key is printed once."""
    from kb.jobs.backup import BackupError, restore
    recovery = typer.prompt("Recovery key", hide_input=True) if with_recovery_key else None
    try:
        r = restore(backup_dir, as_user, embedder=_emb(embedder), recovery_key=recovery)
    except BackupError as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(1)
    print(json.dumps(r, indent=2))
    if r["differences"]:
        raise typer.Exit(2)


quality_app = typer.Typer(no_args_is_help=True, help="Quality: expectations, recordings, runs (Phase 9)")
app.add_typer(quality_app, name="quality")


@quality_app.command("check")
def quality_check_cmd(set_file: str):
    """Load an expectations set and report problems (nothing is run)."""
    from kb.quality.expect import ExpectationError, load
    try:
        s = load(set_file)
    except ExpectationError as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(1)
    print(json.dumps({"set": s.set, **s.count()}, indent=2))


@quality_app.command("record")
def quality_record_cmd(user_id: str, set_file: str,
                       out: str = typer.Option(None, "--out", help="default: <set>.recording.json beside the set")):
    """Save the AI's answers from a user's run (done tasks and recorded answers) as the set's recording."""
    from kb.quality import expect, record
    s = expect.load(set_file)
    rec = record.record(user_id, s)
    path = record.save(rec, out or Path(set_file).with_suffix(".recording.json"))
    print(json.dumps({"path": str(path), "answers": rec.counts(), "ids": len(rec.ids), "skipped": rec.skipped},
                     indent=2))


@quality_app.command("owner-checks")
def quality_owner_checks_cmd(user_id: str):
    """Re-check every correction the owner made: what it changed must still hold."""
    from kb.quality.owner import owner_checks
    print(json.dumps(owner_checks(user_id), indent=2, ensure_ascii=False))


@quality_app.command("baseline")
def quality_baseline_cmd(set_file: str, embedder: str = EmbedOpt):
    """Replay a set and write what passes as its baseline (a deliberate step: the gate compares with it)."""
    from kb.quality import expect, gate, replay, report
    from kb.services import context
    context.set_embedder(_emb(embedder))
    s = expect.load(set_file)
    out = replay.run_files(set_file)
    nums = report.numbers(out, set(s.messages), {q.id for q in s.questions}, {c.id for c in s.corrections})
    if out.gaps:
        typer.echo("the replay has gaps; fix them before writing a baseline:\n" + "\n".join(out.gaps), err=True)
        raise typer.Exit(1)
    p = gate.write(set_file, out, nums)
    ok = sum(r.ok for r in out.results)
    print(f"baseline {p}: {ok} passing, {len(out.results) - ok} known failing")


@quality_app.command("run")
def quality_run_cmd(set_file: str, recording: str = typer.Option(None, "--recording",
                                                                  help="default: <set>.recording.json"),
                    keep: bool = typer.Option(False, "--keep", help="keep the scratch user for inspection"),
                    embedder: str = EmbedOpt):
    """Replay a set with its recording (no AI): checks, numbers per domain, report under <set folder>/runs/."""
    from kb.quality import expect, replay, report
    from kb.services import context
    context.set_embedder(_emb(embedder))
    s = expect.load(set_file)
    out = replay.run_files(set_file, recording, keep_user=keep)
    nums = report.numbers(out, set(s.messages), {q.id for q in s.questions}, {c.id for c in s.corrections})
    doc, path = report.write(Path(set_file), s.set, out, nums)
    print(report.markdown(doc))
    from kb.quality import gate
    worse = gate.check(set_file, out, nums) if gate.path_for(set_file).exists() else []
    print(f"report: {path}" + (f" · scratch user kept: {out.user}" if keep else ""))
    if worse:
        print("WORSE THAN THE BASELINE:\n" + "\n".join(f"  {w}" for w in worse))
        raise typer.Exit(2)


@app.command("bench")
def bench_cmd(to: int = typer.Option(10000, help="grow the benchmark user to this many messages"),
              measure_at: str = typer.Option("", help="also measure on the way, e.g. 30000,50000 (always at --to)"),
              samples: int = typer.Option(30, help="timed calls per kind of question"),
              rebuild_up_to: int = typer.Option(100000, help="time rebuild / backup / restore up to this size"),
              fresh: bool = typer.Option(False, help="start again from nothing (deletes bench/data)"),
              locked: bool = typer.Option(False, help="encryption on: the benchmark user in a locked folder (D-060), "
                                                      "its own data in bench/data-locked")):
    """The scale benchmark (plan 13.1), resumable: grows a synthetic lifelog user to --to messages, carrying on
    from the last session (progress saved every 100 messages; stop it at any time). Report in bench/reports/."""
    from kb import bench
    from kb.config import ROOT
    marks = [int(x) for x in measure_at.split(",") if x.strip()]
    r = bench.run(to, ROOT / "bench" / "reports", measure_at=marks, samples=samples, rebuild_up_to=rebuild_up_to,
                  fresh=fresh, locked=locked, log=typer.echo)
    if r.get("stages"):
        typer.echo(bench.markdown(r))


web_app = typer.Typer(no_args_is_help=True, help="The web app (Phase 11)")
app.add_typer(web_app, name="web")


@web_app.command("build")
def web_build():
    """Build the web app into web/dist; `kb serve` then serves it at / (restart a running server)."""
    import subprocess
    from kb.config import ROOT
    web = ROOT / "web"
    if not (web / "node_modules").exists():
        subprocess.run(["npm", "ci"], cwd=web, check=True)
    subprocess.run(["npm", "run", "build"], cwd=web, check=True)
    typer.echo(f"built {web / 'dist'}")


connectors_app = typer.Typer(no_args_is_help=True, help="Connectors (pull new items from a source)")
app.add_typer(connectors_app, name="connectors")


@connectors_app.command("run")
def connectors_run_cmd(user_id: str, name: str, scope: str = typer.Option(..., "--scope"),
                       context_: str = typer.Option(None, "--context", help="file it under this context (D-044)"),
                       embedder: str = EmbedOpt):
    """Pull now, continuing from the saved position."""
    from kb.services import connectors, context
    if embedder:
        context.set_embedder(_emb(embedder))
    print(connectors.run_connector(user_id, name, scope, context_).model_dump_json(indent=2))


tasks_app = typer.Typer(no_args_is_help=True, help="AI tasks")
app.add_typer(tasks_app, name="tasks")


@tasks_app.command("work")
def tasks_work_cmd(user_id: str, limit: int = typer.Option(20, "--limit"),
                   provider: str = typer.Option(None, "--provider",
                                                help="claude-code | anthropic | groq | openai | local (default: "
                                                     "llm_tasks.server_provider)"),
                   now: bool = typer.Option(False, "--now", help="every waiting task, whatever llm_tasks.executors says"),
                   until_empty: bool = typer.Option(False, "--until-empty",
                                                    help="keep going while tasks follow (sorted → facts → duplicates)"),
                   kinds: list[str] = typer.Option(None, "--kind", help="only these kinds (repeat)"),
                   embedder: str = EmbedOpt):
    """Do waiting AI tasks with a provider now: by default those configured for the server, within the budget and
    llm_tasks.daily_calls. `kb tasks work glen --provider claude-code --now --until-empty` works the whole list
    with Claude Code (D-048)."""
    from kb.services import context
    from kb.tasks import server
    if embedder:
        context.set_embedder(_emb(embedder))
    if until_empty:
        out = server.work_until_empty(user_id, provider, kinds or None, force=now, limit=limit)
    else:
        out = server.work(user_id, limit, provider=provider, force=now, kinds=kinds or None)
    print(out.model_dump_json(indent=2))


@tasks_app.command("consistency")
def tasks_consistency_cmd(provider: str = typer.Option(..., "--provider", help="claude-code | anthropic | groq | "
                                                                             "openai | local"),
                          messages: int = typer.Option(20, "--messages"), runs: int = typer.Option(3, "--runs"),
                          source: str = typer.Option("samples", "--from", help="the user the messages are copied from"),
                          keep: bool = typer.Option(False, "--keep", help="keep the scratch memories"),
                          embedder: str = EmbedOpt):
    """How consistent an AI is (D-048): the same messages sorted and their facts found `--runs` times in scratch
    memories, then compared. Each run makes AI calls (about 2 per message)."""
    from kb.services import context
    from kb.tasks import consistency
    if embedder:
        context.set_embedder(_emb(embedder))
    r = consistency.run(provider, messages, runs, source, keep, progress=lambda m: print(m, file=sys.stderr))
    print(json.dumps({k: v for k, v in r.model_dump().items() if k != "runs"}, indent=2, ensure_ascii=False))


tokens_app = typer.Typer(no_args_is_help=True, help="Access tokens (token mode)")
app.add_typer(tokens_app, name="tokens")


@tokens_app.command("create")
def tokens_create(user_id: str, label: str = typer.Option(..., "--label", help="what the token is for"),
                  days: int = typer.Option(None, "--days", help="until it expires (default auth.token_days; 0 never)"),
                  operator: bool = typer.Option(False, "--operator", help="reads /api/admin only, no memory")):
    """Create a token; it is printed once and only its hash is stored."""
    from kb.api import tokens
    from kb.services.errors import KbError
    try:
        t = tokens.create(user_id, label, role="operator" if operator else "user", days=days)
    except KbError as e:
        typer.echo(f"{e.code}: {e.message}", err=True)
        raise typer.Exit(1)
    typer.echo(t)
    typer.echo(f"(store it now — it cannot be shown again; prefix {t[:tokens.PREFIX_LEN]})", err=True)


@tokens_app.command("list")
def tokens_list():
    from kb.api import tokens
    now = timeutil.now_utc()
    for t in tokens.list_tokens():
        exp = t.get("expires_at")
        state = ("REVOKED" if t["revoked"] else "EXPIRED" if exp and timeutil.parse(exp) <= now
                 else f"active, expires {exp[:10]}" if exp else "active, no expiry (rotate it)")
        typer.echo(f"{t['prefix']}…  {t['user_id']:12} {t.get('role', 'user'):8} {t['label']:24} "
                   f"created {t['created_at'][:10]}  last used {(t.get('last_used') or 'never')[:16]}  {state}")


@tokens_app.command("rotate")
def tokens_rotate(prefix: str):
    """A new token for the same user and label; the old one keeps working for one more day."""
    from kb.api import tokens
    from kb.services.errors import KbError
    try:
        t, old = tokens.rotate(prefix)
    except KbError as e:
        typer.echo(f"{e.code}: {e.message}", err=True)
        raise typer.Exit(1)
    typer.echo(t)
    typer.echo(f"(store it now; {old['prefix']}… keeps working until {old['expires_at'][:16]})", err=True)


@tokens_app.command("revoke")
def tokens_revoke(prefix: str):
    from kb.api import tokens
    from kb.services.errors import KbError
    try:
        t = tokens.revoke(prefix)
    except KbError as e:
        typer.echo(f"{e.code}: {e.message}", err=True)
        raise typer.Exit(1)
    typer.echo(f"revoked {t['prefix']}… ({t['user_id']}, {t['label']})")


def main():
    app()


if __name__ == "__main__":
    sys.exit(main())
