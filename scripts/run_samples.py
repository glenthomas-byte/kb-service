"""Re-run the prototype's 54 sample messages through the real system, one at a time in date order, with an AI agent
doing the thinking steps exactly as a client would (plan 4.11 step 7).

  python scripts/run_samples.py init                  # create user `samples` with the owner's own entry
  python scripts/run_samples.py next                  # store the next message (as typed / sent); prints its task
  python scripts/run_samples.py task <task_id>        # print a task (instructions, input, output schema)
  python scripts/run_samples.py submit <task_id> <result.json>   # submit; prints follow-up tasks
  python scripts/run_samples.py status                # progress and what is waiting
  python scripts/run_samples.py report                # numbers for the comparison with prototype/FINDINGS.md

State (which sample is next) is kept in users/samples/run_state.json. Nothing here reads the answer key."""
import json
import re
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
SAMPLES = ROOT.parent / "samples"
USER = "samples"


def _items() -> list[dict]:
    out = []
    for f in sorted((SAMPLES / "business").glob("*.txt")):
        raw = f.read_text()
        header = raw.partition("\n\n")[0]
        m = re.search(r"thread started (\d{4}-\d{2}-\d{2})(?: (\d{2}:\d{2}))?", header)
        src = re.search(r"source: slack (\S+) / (\S+)", header)
        out.append({"title": f.stem, "channel": "slack", "text": raw.strip(),
                    "received_at": f"{m.group(1)}T{m.group(2) or '12:00'}:00+00:00",
                    "external_id": f"{src.group(1)}/{src.group(2)}" if src else f.stem,
                    "context_ref": f"{src.group(1)}/{src.group(2)}" if src else None})
    raw = (SAMPLES / "personal" / "notes.txt").read_text()
    for block in re.split(r"\n(?=--- \d+ \|)", raw):
        m = re.match(r"--- (\d+) \| received (\S+) \| channel (\S+)\n(.*)", block.strip(), re.S)
        if m:
            out.append({"title": f"note_{m.group(1)}", "channel": m.group(3), "text": m.group(4).strip(),
                        "received_at": f"{m.group(2)}T18:00:00+00:00", "external_id": f"note_{m.group(1)}"})
    return sorted(out, key=lambda i: (i["received_at"], i["title"]))


def _state_path():
    from kb.store.layout import user_root
    return user_root(USER) / "run_state.json"


def _state() -> dict:
    p = _state_path()
    return json.loads(p.read_text()) if p.exists() else {"next": 0, "done": []}


def _save(st: dict) -> None:
    _state_path().write_text(json.dumps(st, indent=1))


def _print_task(t, full=True) -> None:
    d = t.model_dump(mode="json")
    if not full:
        d = {k: d[k] for k in ("id", "kind", "status")}
    print(json.dumps(d, indent=1, ensure_ascii=False))


def main(argv: list[str]) -> None:
    from kb.services import context
    cmd = argv[0] if argv else "status"
    if cmd == "init":
        from kb.embed.base import get_embedder
        from kb.store.commit import commit, CommitSet
        from kb.store.users import init_user
        from kb.schema.models import Entity
        from kb.ids import uuid7
        from kb import timeutil
        emb = get_embedder()
        init_user(USER, embedder=emb)
        now = timeutil.now_utc()
        me = Entity(id=uuid7(), type="person", name="Glen Thomas", aliases=["me"], schema_version="1.1.0+0",
                    created_at=now, updated_at=now)
        commit(CommitSet(user_id=USER, reason="the owner's own entry", by="user", entities_upsert=[me]), embedder=emb)
        _save({"next": 0, "done": []})
        print(f"user {USER} ready; {len(_items())} samples")
        return
    if cmd == "next":
        from kb.ingest.raw import RawItem
        from kb.services.ingest import ingest
        st, items = _state(), _items()
        if st["next"] >= len(items):
            print("ALL DONE")
            return
        it = items[st["next"]]
        r = ingest(USER, [RawItem(channel=it["channel"], text=it["text"], external_id=it["external_id"],
                                  context_ref=it.get("context_ref"),
                                  received_at=datetime.fromisoformat(it["received_at"]))], interactive=True)
        st["done"].append({"n": st["next"] + 1, "title": it["title"], "source_id": r.items[0].source_id})
        st["next"] += 1
        _save(st)
        print(f"SAMPLE {st['next']}/{len(items)}: {it['title']} ({it['channel']}, {it['received_at'][:10]})")
        for t in r.tasks:
            _print_task(t)
        return
    if cmd == "task":
        from kb.tasks import queue
        _print_task(queue.get(USER, argv[1]))
        return
    if cmd == "submit":
        from kb.services import tasks as task_svc
        result = json.loads(Path(argv[2]).read_text())
        out = task_svc.submit_task(USER, argv[1], result, model=argv[3] if len(argv) > 3 else "claude-subagent")
        print(json.dumps({"status": out.status, "follow_up": [t.id for t in out.follow_up_tasks]}))
        for t in out.follow_up_tasks:
            _print_task(t)
        return
    if cmd == "status":
        from kb.services.review import pending
        from kb.services.tasks import task_summary
        st = _state()
        print(json.dumps({"next": st["next"], "of": len(_items()), "open_tasks": task_summary(USER).open,
                          "waiting_for_owner": pending(USER, limit=100).totals}, indent=1))
        return
    if cmd == "report":
        report()
        return
    raise SystemExit(__doc__)


def report() -> None:
    from collections import Counter
    from kb.content import sources as src_mod
    from kb.services.context import ctx
    from kb.services.review import _all_proposals
    from kb.store import nodes
    c = ctx(USER)
    props = _all_proposals(c)
    ents = [nodes._read(p) for p in nodes.iter_node_paths(c.kp)]
    live = [e for e in ents if not e.tombstone]
    links = {l.id: l for e in live for l in e.links}
    st = _state()
    tiers = Counter()
    noise = []
    for d in st["done"]:
        s = src_mod.load(c.cp, d["source_id"])
        tiers[s.tier + (" (noise)" if s.noise else "")] += 1
        if s.noise:
            noise.append(d["title"])
    notes = Counter((n.rule, n.action) for p in props for n in p.notes)
    print(json.dumps({
        "messages": len(st["done"]), "message_tiers": dict(tiers), "noise": noise,
        "proposals": dict(Counter(f"{p.kind}:{p.status}" for p in props)),
        "waiting_for_owner": dict(Counter(f"{p.kind}:{','.join(p.flags)}" for p in props if p.status == "open")),
        "entities": dict(Counter(e.type for e in live)), "facts": len(links),
        "facts_by_status": dict(Counter(str(l.status.value) for l in links.values())),
        "facts_ended": sum(1 for l in links.values() if l.valid_to),
        "check_notes": {f"{r}:{a}": n for (r, a), n in notes.most_common()},
    }, indent=1))


if __name__ == "__main__":
    main(sys.argv[1:])
