"""A live quality run (plan 9.3 live mode, D-035 item 3): an AI agent does every thinking step the way a client AI
does — the tasks, the question breakdowns and answers, the corrections — while this script checks the results
against the set's expectations as they arrive. The agent sees only what a client sees (never the expectations).

  python scripts/quality_live.py <set> start            # (operator) a scratch user for this set's live run
  python scripts/quality_live.py <set> next             # store the next message; prints the AI tasks it starts
  python scripts/quality_live.py <set> task <id>        # one task in full (instructions, input, output schema)
  python scripts/quality_live.py <set> submit <id> <result.json>   # prints any follow-up tasks
  python scripts/quality_live.py <set> question         # the next question (after the messages)
  python scripts/quality_live.py <set> schema           # query_schema: the breakdown format and vocabulary
  python scripts/quality_live.py <set> retrieve <plan.json> [--wide]
  python scripts/quality_live.py <set> record <material_id> <answer.json>   # {answer, cited, confidence, needs_clarification}
  python scripts/quality_live.py <set> correction       # the owner's words for the current correction
  python scripts/quality_live.py <set> correction_schema
  python scripts/quality_live.py <set> correct <changes.json>
  python scripts/quality_live.py <set> find <name> | node <id> | timeline [--since D] [--until D] [--entity N]
  python scripts/quality_live.py <set> status
  python scripts/quality_live.py <set> finish           # (operator) numbers, report, a new recording

<set> is personal or business."""
import json
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
SETS = {"personal": ROOT / "quality" / "personal" / "expected.yaml",
        "business": ROOT.parent / "samples" / "quality" / "business.yaml"}


def _user(name: str) -> str:
    return f"quality-{name}-live"


def _state_path(name: str) -> Path:
    from kb.store.layout import user_root
    return user_root(_user(name)) / "live_state.json"


def _load(name: str) -> dict:
    p = _state_path(name)
    if not p.exists():
        raise SystemExit(f"no live run for {name}: the operator starts it with `start`")
    return json.loads(p.read_text())


def _save(name: str, st: dict) -> None:
    _state_path(name).write_text(json.dumps(st, indent=1, ensure_ascii=False))


def _steps(s) -> list[list]:
    later = {q for c in s.corrections for q in [c.ask_first, *c.ask_after] if q}
    steps = [["q", q.id, False] for q in s.questions if q.id not in later and not q.by_hand]
    for c in s.corrections:
        if c.ask_first:
            steps.append(["q", c.ask_first, False])
        steps.append(["c", c.id, False])
        steps += [["q", q, True] for q in c.ask_after]
    return steps


def _print_task(t, st: dict) -> None:
    show_instr = t.kind not in st["kinds_seen"]
    if show_instr:
        st["kinds_seen"].append(t.kind)
    print(json.dumps({"task_id": t.id, "kind": t.kind,
                      "instructions": t.instructions if show_instr else
                      f"(as before for {t.kind}; `task {t.id}` shows them again)",
                      "input": t.input, "output_schema": t.output_schema if show_instr else "(as before)"},
                     indent=1, ensure_ascii=False))


def _results(st: dict, rs) -> None:
    st["results"] += [r.model_dump() for r in rs]


def main(argv: list[str]) -> None:
    if len(argv) < 2 or argv[0] not in SETS:
        raise SystemExit(__doc__)
    name, cmd, args = argv[0], argv[1], argv[2:]
    from kb import timeutil
    from kb.quality import expect
    s = expect.load(SETS[name])
    uid = _user(name)
    if cmd == "start":
        from kb.embed.base import get_embedder
        from kb.quality import replay
        from kb.services import context
        from kb.store.layout import user_root
        if user_root(uid).exists():
            raise SystemExit(f"{uid} exists: remove it first for a fresh run")
        as_of = date.fromisoformat(s.as_of)
        moment = datetime(as_of.year, as_of.month, as_of.day, 18, 0, tzinfo=timezone.utc)
        context.set_embedder(get_embedder())
        with timeutil.shifted(moment):
            replay._scratch_user(s, context.embedder(), uid)
        st = {"set": name, "next": 0, "offset": (moment - datetime.now(timezone.utc)).total_seconds(),
              "kinds_seen": [], "titles": {}, "phase": "messages", "step": 0, "steps": _steps(s), "results": [],
              "answers": {}, "started_at": timeutil.iso(datetime.now(timezone.utc))}
        _save(name, st)
        print(f"live run ready: {uid}, {len(s.questions)} questions, {len(s.corrections)} corrections")
        return
    st = _load(name)
    with timeutil.shifted(datetime.now(timezone.utc) + timedelta(seconds=st["offset"])):
        _run(name, cmd, args, s, uid, st)
    _save(name, st)


def _run(name, cmd, args, s, uid, st) -> None:
    from kb.quality import checks as checks_mod
    from kb.quality import samples as samples_mod
    from kb.services import context
    from kb.embed.base import get_embedder
    from kb.tasks import queue
    context.set_embedder(get_embedder())
    items = samples_mod.load(s.path.parent / s.messages_file)
    as_of = date.fromisoformat(s.as_of)
    if cmd == "next":
        queue.claim(uid, limit=20)                          # waiting ones become the agent's
        open_ = _open(uid)
        if open_:
            print(f"{len(open_)} task(s) still to do first:")
            for t in open_:
                _print_task(t, st)
            return
        if st["next"] >= len(items):
            print("ALL MESSAGES DONE — now run `question`")
            return
        from kb.ingest.raw import RawItem
        from kb.services.ingest import ingest
        it = items[st["next"]]
        r = ingest(uid, [RawItem(channel=it["channel"], text=it["text"], external_id=it["external_id"],
                                 context_ref=it.get("context_ref"),
                                 received_at=datetime.fromisoformat(it["received_at"]))], interactive=True)
        st["titles"][it["title"]] = r.items[0].source_id
        st["next"] += 1
        print(f"MESSAGE {st['next']}/{len(items)} stored ({it['channel']}, received {it['received_at'][:10]}); "
              f"{len(r.tasks)} task(s):")
        for t in r.tasks:
            _print_task(t, st)
        if st["next"] == len(items) and not r.tasks:
            _messages_done(s, uid, st, as_of)
    elif cmd == "task":
        t = queue.get(uid, args[0])
        st["kinds_seen"] = [k for k in st["kinds_seen"] if k != t.kind]
        _print_task(t, st)
    elif cmd == "submit":
        from kb.services import tasks as task_svc
        result = json.loads(Path(args[1]).read_text())
        o = task_svc.submit_task(uid, args[0], result, model="claude-subagent-live")
        print(json.dumps({"status": o.status, "follow_up_tasks": len(o.follow_up_tasks)}))
        for t in o.follow_up_tasks:
            _print_task(t, st)
        queue.claim(uid, limit=20)
        rest = [t for t in _open(uid) if t.id not in {x.id for x in o.follow_up_tasks}]
        for t in rest:
            _print_task(t, st)
        if not o.follow_up_tasks and not rest:
            if st["next"] >= len(items) and st["phase"] == "messages":
                _messages_done(s, uid, st, as_of)
            else:
                print("no more tasks for this message — run `next`")
    elif cmd in ("question", "correction"):
        _current(s, st)
    elif cmd == "schema":
        from kb.services.misc import query_schema
        print(json.dumps(query_schema(uid), indent=1))
    elif cmd == "retrieve":
        from kb.retrieve.retrieve import retrieve
        m = retrieve(uid, json.loads(Path(args[0]).read_text()), wide="--wide" in args)
        print(m.model_dump_json(indent=1, exclude={"plan"}))
    elif cmd == "record":
        _record(s, uid, st, args, as_of)
    elif cmd == "correction_schema":
        from kb.correct.changes import schema_for
        print(json.dumps(schema_for(uid), indent=1))
    elif cmd == "correct":
        _correct(s, uid, st, args, as_of)
    elif cmd == "find":
        from kb.services.read import find
        print(find(uid, " ".join(args)).model_dump_json(indent=1))
    elif cmd == "node":
        from kb.services.read import get_node
        print(get_node(uid, args[0], include_closed_links=True).model_dump_json(indent=1))
    elif cmd == "timeline":
        from kb.timeline.timeline import timeline
        opt = lambda k: args[args.index(k) + 1] if k in args else None
        print(timeline(uid, opt("--since"), opt("--until"), None, opt("--entity")).model_dump_json(indent=1))
    elif cmd == "status":
        print(json.dumps({"phase": st["phase"], "messages": f"{st['next']}/{len(items)}",
                          "step": f"{st['step']}/{len(st['steps'])}", "checks": len(st["results"])}))
    elif cmd == "finish":
        _finish(s, uid, st)
    else:
        raise SystemExit(__doc__)


def _open(uid: str) -> list:
    from kb.tasks.queue import TaskPaths, _open_tasks
    return _open_tasks(TaskPaths.for_user(uid))


def _messages_done(s, uid, st, as_of) -> None:
    from kb.quality import checks as checks_mod
    snap = checks_mod.Snapshot.take(uid, as_of, st["titles"])
    for title, c in s.messages.items():
        _results(st, checks_mod.run(c, snap, title, s.domain))
    st["phase"] = "questions"
    print("ALL MESSAGES DONE — now run `question`")


def _current(s, st) -> None:
    if st["phase"] == "messages":
        print("messages first: run `next` until ALL MESSAGES DONE")
        return
    if st["step"] >= len(st["steps"]):
        print("ALL DONE — nothing more to answer")
        return
    kind, sid, _ = st["steps"][st["step"]]
    if kind == "q":
        q = next(x for x in s.questions if x.id == sid)
        print(json.dumps({"question": q.question, "how_to": "run `schema` for the breakdown format, write the "
                          "breakdown to a file, `retrieve` it, then answer from the material only and `record "
                          "<material_id> answer.json` ({answer, cited, confidence, needs_clarification})"},
                         indent=1, ensure_ascii=False))
    else:
        c = next(x for x in s.corrections if x.id == sid)
        prev = st["answers"].get(c.ask_first) if c.ask_first else None
        print(json.dumps({"the_owner_says": c.owner_said,
                          **({"about_your_answer": prev["text"], "answer_id": prev["answer_id"]} if prev else {}),
                          "how_to": "run `correction_schema`, look things up with `find` / `node` / `timeline` if "
                                    "needed, write the operations to a file and run `correct changes.json`"},
                         indent=1, ensure_ascii=False))


def _record(s, uid, st, args, as_of) -> None:
    from kb.quality import checks as checks_mod
    from kb.quality.expect import FactPattern
    from kb.quality.replay import _cite_ok
    from kb.retrieve import retrieve as retrieve_mod
    from kb.retrieve.answers import record_answer
    kind, qid, after = st["steps"][st["step"]] if st["step"] < len(st["steps"]) else (None, None, None)
    if kind != "q":
        raise SystemExit("no question is waiting for an answer (run `question` or `correction`)")
    q = next(x for x in s.questions if x.id == qid)
    x = json.loads(Path(args[1]).read_text())
    out = record_answer(uid, args[0], x["answer"], x["cited"], x["confidence"], x.get("needs_clarification"),
                        model="claude-subagent-live")
    m = retrieve_mod.load(uid, args[0])
    snap = checks_mod.Snapshot.take(uid, as_of, st["titles"])
    rs = []
    add = lambda k, t, ok, d="": rs.append(checks_mod.Result(id=f"{qid} · {k} · {t}", scope=qid, kind=k, ok=ok,
                                                             detail=d, domain=q.domain))
    add("citations", "the cited items are in the material", True, f"{len(x['cited'])} cited")
    for k in q.must_say:
        add("say", k, checks_mod._any(x["answer"], k))
    for k in q.must_not_say:
        add("not_say", k, not checks_mod._any(x["answer"], k))
    for c in q.must_cite:
        ok = _cite_ok(c, m, snap)
        add("cite", c, ok, "in the material" if ok else "not in the material")
    _results(st, rs)
    st["answers"][qid] = {"text": x["answer"], "answer_id": out.answer_id}
    st["step"] += 1
    print(json.dumps({"answer_id": out.answer_id, "caveats": out.caveats}, indent=1))
    _current(s, st)


def _correct(s, uid, st, args, as_of) -> None:
    from kb.quality import checks as checks_mod
    from kb.services.errors import KbError
    from kb.services.review import correct
    kind, cid, _ = st["steps"][st["step"]] if st["step"] < len(st["steps"]) else (None, None, None)
    if kind != "c":
        raise SystemExit("no correction is waiting (run `question` or `correction`)")
    c = next(x for x in s.corrections if x.id == cid)
    aid = (st["answers"].get(c.ask_first) or {}).get("answer_id") if c.ask_first else None
    changes = json.loads(Path(args[0]).read_text())
    try:
        o = correct(uid, c.owner_said, answer_id=aid, changes=changes)
    except KbError as e:                       # refused: the agent may fix and resubmit
        print(json.dumps({"refused": e.message, "hint": e.hint}, indent=1))
        return
    print(o.model_dump_json(indent=1, exclude={"answer_again"}) if hasattr(o, "model_dump_json") else o)
    snap = checks_mod.Snapshot.take(uid, as_of, st["titles"])
    _results(st, [checks_mod.Result(id=f"{cid} · applied · the correction is applied", scope=cid, kind="applied",
                                    ok=True, detail=getattr(o, "status", ""), domain=c.domain),
                  *checks_mod.run(c.then, snap, cid, c.domain)])
    st["step"] += 1
    _current(s, st)


def _finish(s, uid, st) -> None:
    from collections import Counter
    from kb.quality import checks as checks_mod
    from kb.quality import gate, record, report
    from kb.quality.replay import RunOut, _load_numbers
    from kb.tasks.queue import TaskPaths
    from kb.tasks.models import LLMTask
    tp = TaskPaths.for_user(uid)
    done = [LLMTask.model_validate_json(p.read_text()) for p in tp.done.rglob("*.json")]
    out = RunOut(set=s.set, mode="live", user=uid, as_of=s.as_of, started_at=st["started_at"],
                 results=[checks_mod.Result(**r) for r in st["results"]],
                 tasks=dict(Counter(t.kind for t in done)), messages=st["next"],
                 answers={k: v["text"] for k, v in st["answers"].items()})
    answered = {r.scope for r in out.results}
    for kind, qid, _ in st["steps"][st["step"]:]:
        out.results.append(checks_mod.Result(id=f"{qid} · answered · a recorded answer", scope=qid, kind="answered",
                                             ok=False, detail="not reached in the live run"))
    del answered
    snap = checks_mod.Snapshot.take(uid, date.fromisoformat(s.as_of), st["titles"])
    _load_numbers(uid, snap, out)
    nums = report.numbers(out, set(s.messages), {q.id for q in s.questions}, {c.id for c in s.corrections})
    doc, path = report.write(s.path, s.set, out, nums)
    print(report.markdown(doc))
    rec = record.record(uid, s)
    rp = record.save(rec, s.path.with_name(f"{s.path.stem}.recording-live-{st['started_at'][:10]}.json"))
    print(f"report: {path}\nnew recording: {rp} ({rec.counts()})")
    worse = gate.check(s.path, out, nums)
    print("compared with the replay baseline:\n" + ("\n".join(f"  {w}" for w in worse) or "  nothing worse"))


if __name__ == "__main__":
    main(sys.argv[1:])
