"""The scale benchmark (plan 13.1, D-038 item 1): a synthetic lifelog user grown in stages (1k → 10k → 100k
messages), measured at each stage through the real write and read paths with the real embedding model.

No AI: the generator writes each message together with the facts it states, and the facts are stored the way an
accepted extraction is (review by exception, `review_split.store`), so every index, vector, mention, git commit and
archive move happens as it would for real. Each run uses its own users and backups folders (`bench/data/`), never
the real ones, and the scheduler never sees them.

Measured per stage: seconds per message to store (ingest) and to take its facts; latency (p50 / p95) of name search,
word search, meaning search, an entry's messages, `retrieve`, `get_node`, `timeline`, `list_nodes`; disk per area and
index; and, when asked, rebuild, backup and restore times. Results: `bench/reports/<stamp>.json` and `.md`."""
import json
import os
import pickle
import random
import resource
import shutil
import statistics
import subprocess
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path

from kb import config, timeutil

FIRST = ("Ana Ben Carla Dev Elif Femi Gita Hugo Ines Jamal Kai Lena Marcus Nina Omar Priya Quinn Raj Sara Theo Uma "
         "Vik Wen Xavi Yara Zoe Aiden Bea Caleb Dana Eli Farah Gus Hana Ivan Jade Kofi Lior Mia Noor Owen Pia Ravi "
         "Sana Tariq Una Vera Will Yuki Zane").split()
LAST = ("Patel Okafor Brooks Mehta Raman Whitfield Henderson Nguyen Garcia Kim Silva Novak Ito Haddad Larsen Moreau "
        "Costa Ibrahim Rossi Becker Tanaka Kowalski Fischer Hughes Evans Ortiz Shah Khan Lopez Park").split()
ORG_A = "Acme Globex Initech Umbrella Northwind Contoso Fabrikam Loomwork Hooli Vandelay Stark Wayne Tyrell Soylent".split()
ORG_B = "Labs Foods Logistics Health Bank Media Rail Freight Studio Partners Systems Capital".split()
PLACES = "Boulder Denver Austin Dallas Portland Seattle Chicago Lisbon Berlin Tokyo Toronto Nairobi Lima Oslo".split()
WORDS = ("reward offer cohort redemption revenue cube metadata category brand retailer impression spend purchase "
         "model incremental measurement contract audit pipeline daily weekly scaled raw gallery").split()
TOPICS = ("the quarterly numbers", "a late delivery", "the new dashboard", "an offsite", "the hiring plan",
          "a customer escalation", "the migration", "a budget question", "the launch date", "a data discrepancy")


@dataclass
class World:
    rng: random.Random
    me: object
    people: list = field(default_factory=list)
    orgs: list = field(default_factory=list)
    places: list = field(default_factory=list)
    tables: list = field(default_factory=list)
    thread: int = 0


# ---------------------------------------------------------------- the synthetic user
def _entities(w: World, n_people: int, n_orgs: int, n_tables: int) -> list:
    from kb.schema.models import Entity
    now = timeutil.now_utc()
    mk = lambda t, name: Entity(id=_id(), type=t, name=name, schema_version="1.3.0", created_at=now, updated_at=now)
    seen, new = {e.name for e in w.people}, []
    while len(w.people) < n_people:
        name = f"{w.rng.choice(FIRST)} {w.rng.choice(LAST)}"
        if name in seen:
            name = f"{name} {len(w.people)}"                    # many people share names in a large life
        seen.add(name)
        e = mk("person", name)
        w.people.append(e); new.append(e)
    while len(w.orgs) < n_orgs:
        e = mk("organization", f"{w.rng.choice(ORG_A)} {w.rng.choice(ORG_B)} {len(w.orgs)}")
        w.orgs.append(e); new.append(e)
    if not w.places:
        w.places = [mk("place", p) for p in PLACES]
        new += w.places
    while len(w.tables) < n_tables:
        e = mk("table", f"main.{w.rng.choice(WORDS)}.{w.rng.choice(WORDS)}_{w.rng.choice(WORDS)}_{len(w.tables)}_v1")
        w.tables.append(e); new.append(e)
    return new


def _id() -> str:
    from kb.ids import uuid7
    return uuid7()


def _message(w: World, i: int, day) -> tuple:
    """(RawItem, facts) — facts as (from, type, to, quote); every quote is in the text."""
    from kb.ingest.raw import RawItem
    from kb.schema.models import Participant
    r, a, b = w.rng, w.rng.choice(w.people), w.rng.choice(w.people)
    org, place = r.choice(w.orgs), r.choice(w.places)
    kind = r.random()
    if kind < 0.4:                                               # the owner's own note
        q = f"{a.name} works at {org.name}"
        text = f"Lunch with {a.name} near {place.name}. {q} now and is busy with {r.choice(TOPICS)}."
        return RawItem(channel="chat", text=text, received_at=day), [(a, "works_at", org, q), (w.me, "knows", a, f"Lunch with {a.name}")]
    if kind < 0.8:                                               # a work thread on Slack
        t1, t2 = r.choice(w.tables), r.choice(w.tables)
        if r.random() < 0.3:
            w.thread += 1
        q = f"{t1.name} is built from {t2.name}"
        text = (f"@{a.name}: Does {t1.name} include {r.choice(WORDS)} rows?\n@{b.name}: Yes — {q}, filtered on "
                f"{r.choice(WORDS)}. See {r.choice(TOPICS)}.")
        return RawItem(channel="slack", context_ref=f"C1/{w.thread}", text=text, received_at=day,
                       author=Participant(name=a.name)), ([(t1, "derived_from", t2, q)] if t1.id != t2.id else [])
    q = f"{b.name} is moving to {place.name}"                     # an email
    text = (f"Hi,\n\nQuick note about {r.choice(TOPICS)}. {q} next month and will keep working with {org.name}.\n\n"
            f"Best,\n{a.name}")
    return RawItem(channel="email", text=text, received_at=day, author=Participant(name=a.name, email=f"m{i}@x.test")), \
        [(b, "lives_in", place, q)]


# ---------------------------------------------------------------- measuring
@contextmanager
def _env(root: Path, locked: bool = False):
    """The benchmark's own folders; `locked` (D-060): encryption on, with its own test key file, in that folder."""
    keys = ("KB_USERS_ROOT", "KB_BACKUPS_ROOT", "KB_KEY_FILE", "KB__ENCRYPTION__MODE")
    old = {k: os.environ.get(k) for k in keys}
    os.environ["KB_USERS_ROOT"], os.environ["KB_BACKUPS_ROOT"] = str(root / "users"), str(root / "backups")
    if locked:
        os.environ["KB_KEY_FILE"], os.environ["KB__ENCRYPTION__MODE"] = str(root / "keyservice.key"), "standard"
    config.load(reload=True)
    try:
        yield
    finally:
        if locked:
            from kb.crypt import lockedfolder
            lockedfolder.close_all()
        for k, v in old.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
        config.load(reload=True)


def _rss_mb() -> float:
    """Peak memory so far (macOS reports bytes, Linux kilobytes)."""
    r = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return round(r / (1024 * 1024) if os.uname().sysname == "Darwin" else r / 1024, 1)


def _timed(fn, n: int) -> dict:
    out = []
    for _ in range(n):
        t0 = time.perf_counter()
        fn()
        out.append((time.perf_counter() - t0) * 1000)
    out.sort()
    return {"p50_ms": round(statistics.median(out), 1), "p95_ms": round(out[min(len(out) - 1, int(len(out) * 0.95))], 1),
            "max_ms": round(out[-1], 1), "n": n}


def _du(p: Path) -> int:
    if not p.exists():
        return 0
    r = subprocess.run(["du", "-sk", str(p)], capture_output=True, text=True)
    return int(r.stdout.split()[0]) * 1024 if r.returncode == 0 else 0


def _disk(user_root: Path) -> dict:
    k, c = user_root / "knowledge", user_root / "content"
    parts = {"knowledge": k, "knowledge/.git": k / ".git", "knowledge/indexes": k / "indexes",
             "content": c, "content/indexes": c / "indexes", "tasks": user_root / "tasks", "answers": user_root / "answers"}
    out = {name: _du(p) for name, p in parts.items()}
    for p in sorted((c / "indexes").iterdir()) if (c / "indexes").exists() else []:
        out[f"content/indexes/{p.name}"] = _du(p)
    for p in sorted((k / "indexes").iterdir()) if (k / "indexes").exists() else []:
        out[f"knowledge/indexes/{p.name}"] = _du(p)
    return out


def _queries(user: str, w: World, samples: int) -> dict:
    from kb.retrieve import retrieve as rmod
    from kb.retrieve.query_plan import QueryPlan
    from kb.services import messages, overview, read
    from kb.timeline import timeline as tl
    r = w.rng
    person = lambda: r.choice(w.people)
    plan = lambda: QueryPlan.model_validate({
        "question": "Where does this person work?", "mentions": [{"text": person().name, "type": "person", "role": "subject"}],
        "ask": {"relation": "works_at", "what": "their employer"}, "constraints": {"status": "current"},
        "answer_shape": "value"})
    return {
        "find (name)": _timed(lambda: read.find(user, person().name, use_vectors=False), samples),
        "find (meaning)": _timed(lambda: read.find(user, f"someone at {r.choice(w.orgs).name}"), samples),
        "search_messages (words + meaning)": _timed(
            lambda: messages.search_messages(user, f"{r.choice(WORDS)} {r.choice(WORDS)} {r.choice(TOPICS)}",
                                             None, None, None, None, None, None, 10), samples),
        "search_messages (an entry's)": _timed(
            lambda: messages.search_messages(user, None, person().id, None, None, None, None, None, 10), samples),
        "retrieve (a question)": _timed(lambda: rmod.retrieve(user, plan()), samples),
        "get_node": _timed(lambda: read.get_node(user, person().id), samples),
        "timeline (90 days)": _timed(lambda: tl.timeline(user), max(3, samples // 4)),
        "list_nodes (first page)": _timed(lambda: overview.list_nodes(user, limit=50), max(3, samples // 4)),
    }


# ---------------------------------------------------------------- the run (resumable)
DATA = config.ROOT / "bench" / "data"
STATE = DATA / "state.pkl"
BATCH = 100
MINUTES_APART = 15                       # one generated message every 15 minutes: 100k cover about 3 years


def _save_state(state: dict) -> None:
    tmp = STATE.with_suffix(".tmp")
    tmp.write_bytes(pickle.dumps(state))
    os.replace(tmp, STATE)                                      # a stop mid-write keeps the previous state


def _fresh(seed: int, emb) -> dict:
    from kb.schema.models import Entity
    from kb.store.commit import CommitSet, commit
    from kb.store.users import init_user
    locked = config.get("encryption", "mode", default="off") == "standard"
    if locked:                                                  # D-060: the benchmark user in a locked folder
        from kb.crypt import lockedfolder
        lockedfolder.prepare_new("bench")
    init_user("bench", embedder=emb)
    now = timeutil.now_utc()
    me = Entity(id=_id(), type="person", name="Me Owner", aliases=["me"], schema_version="1.3.0",
                created_at=now, updated_at=now)
    commit(CommitSet(user_id="bench", reason="bench: me", by="user", entities_upsert=[me]), embedder=emb)
    stamp = now.strftime("%Y%m%dT%H%M%SZ")
    return {"world": World(rng=random.Random(seed), me=me), "done": 0, "start_day": now - timedelta(days=3 * 365),
            "segment": {"messages": 0, "ingest_s": 0.0, "facts_s": 0.0, "entries_s": 0.0}, "stamp": stamp,
            "report": {"started_at": timeutil.iso(now), "seed": seed, "stages": [], "sessions": [], "locked": locked,
                       "machine": subprocess.run(["uname", "-mrs"], capture_output=True, text=True).stdout.strip(),
                       "embedding_model": emb.model_name}}


def run(to: int, out_dir: Path, *, measure_at: list[int] | None = None, samples: int = 30,
        rebuild_up_to: int = 100_000, seed: int = 7, fresh: bool = False, locked: bool = False,
        data_name: str | None = None, log=print) -> dict:
    """Grow the benchmark user to `to` messages, carrying on from where the last session stopped (state saved after
    every batch of 100), and measure at each size in `measure_at` (default: `to`). Stop it at any time: the next run
    continues from the last saved batch. `fresh` starts again from nothing."""
    from kb.embed.base import get_embedder
    from kb.services import context
    global DATA, STATE
    DATA = config.ROOT / "bench" / (data_name or ("data-locked" if locked else "data"))   # each run its own user
    STATE = DATA / "state.pkl"
    if fresh:
        shutil.rmtree(DATA, ignore_errors=True)
    DATA.mkdir(parents=True, exist_ok=True)
    marks = sorted({*(measure_at or []), to})
    with _env(DATA, locked):
        emb = get_embedder()
        context.set_embedder(emb)
        state = pickle.loads(STATE.read_bytes()) if STATE.exists() else _fresh(seed, emb)
        report, done = state["report"], state["done"]
        if done >= to:
            log(f"already at {done:,} messages")
            return report
        session = {"from": done, "to": to, "started_at": timeutil.iso(timeutil.now_utc())}
        report["sessions"].append(session)
        log(f"{'resuming at' if done else 'starting from'} {done:,} messages → {to:,}")
        while done < to:
            stop = min(to, next(m for m in marks if m > done), (done // BATCH + 1) * BATCH)
            _batch(state, done, stop, emb)
            done = state["done"] = stop
            if done in marks:
                _measure(state, samples, rebuild_up_to, emb, log)
                _write(out_dir, state)
            _save_state(state)
            if done % 2000 == 0:
                log(f"  {done:,} messages")
        session["ended_at"] = timeutil.iso(timeutil.now_utc())
        _save_state(state)
        _write(out_dir, state)
    return report


def _batch(state: dict, start: int, stop: int, emb) -> None:
    """Messages start…stop-1: new entries first (the generated people grow with the messages), then the messages,
    then their facts. A batch cut short is done again on resume: messages already stored are recognised as
    duplicates, and their facts are stored if they were not yet."""
    from kb.extract import review_split
    from kb.schema.models import Proposal, ProposedEntity, ProposedLink, Resolution
    from kb.services.ingest import ingest
    from kb.store.commit import CommitSet, commit
    w, seg = state["world"], state["segment"]
    t0 = time.perf_counter()
    new = _entities(w, min(5000, max(50, stop // 20)), max(20, stop // 100), max(20, stop // 200))
    for i in range(0, len(new), 500):
        commit(CommitSet(user_id="bench", reason="bench: entries", by="user", entities_upsert=new[i:i + 500]),
               embedder=emb)
    seg["entries_s"] += time.perf_counter() - t0
    if new:
        _save_state(state)             # the new entries are kept: a resumed batch reuses them, same messages again
    batch = [_message(w, i, state["start_day"] + timedelta(minutes=MINUTES_APART * i)) for i in range(start, stop)]
    t0 = time.perf_counter()
    out = ingest("bench", [m for m, _ in batch])
    seg["ingest_s"] += time.perf_counter() - t0
    t0 = time.perf_counter()
    for item, (_, facts) in zip(out.items, batch):
        if not facts or (item.duplicate and item.tier == "archive"):
            continue
        ents = {e.id: e for f in facts for e in (f[0], f[2])}
        review_split.store("bench", Proposal(
            id=_id(), kind="extraction", source_ids=[item.source_id], created_at=timeutil.now_utc(),
            entities=[ProposedEntity(ref=e.id, type=e.type, name=e.name,
                                     resolution=Resolution(decision="match", matched_id=e.id)) for e in ents.values()],
            links=[ProposedLink(from_ref=a.id, type=t, to_ref=c.id, evidence=q, confidence=0.95) for a, t, c, q in facts]))
    seg["facts_s"] += time.perf_counter() - t0
    seg["messages"] += stop - start


def _measure(state: dict, samples: int, rebuild_up_to: int, emb, log) -> None:
    import warnings
    from kb.jobs.compact import compact
    w, seg, done = state["world"], state["segment"], state["done"]
    peak = {"after storing": _rss_mb()}
    log(f"{done:,} messages: stored; compacting, then measuring")
    t0 = time.perf_counter()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")                         # nothing else reads the benchmark user
        comp = compact("bench", keep=timedelta(0))
    t_compact = time.perf_counter() - t0
    peak["after compaction"] = _rss_mb()
    queries = _queries("bench", w, samples)
    peak["after lookups"] = _rss_mb()
    n = max(1, seg["messages"])
    stage = {"messages": done, "entries": 1 + len(w.people) + len(w.orgs) + len(w.places) + len(w.tables),
             "added": seg["messages"], "entries_commit_s": round(seg["entries_s"], 1),
             "ingest_ms_per_message": round(1000 * seg["ingest_s"] / n, 1),
             "facts_ms_per_message": round(1000 * seg["facts_s"] / n, 1),
             "compact_s": round(t_compact, 1),
             "compact_mb": [round(comp["before_bytes"] / 1e6, 1), round(comp["after_bytes"] / 1e6, 1)],
             "queries": queries, "disk_bytes": _disk(config.users_root() / "bench"), "peak_memory_mb": peak,
             "measured_at": timeutil.iso(timeutil.now_utc())}
    if done <= rebuild_up_to:
        stage.update(_maintenance("bench", emb, peak))
    stage["max_rss_mb"] = _rss_mb()                             # this session's peak (a new session starts low)
    state["report"]["stages"].append(stage)
    state["segment"] = {"messages": 0, "ingest_s": 0.0, "facts_s": 0.0, "entries_s": 0.0}
    log(f"{done:,} messages: {json.dumps({k: v for k, v in stage.items() if k not in ('queries', 'disk_bytes')})}")


def _write(out_dir: Path, state: dict) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    r = state["report"]
    (out_dir / f"{state['stamp']}.json").write_text(json.dumps(r, indent=1) + "\n")
    if r["stages"]:
        (out_dir / f"{state['stamp']}.md").write_text(markdown(r))


def _maintenance(user: str, emb, peak: dict) -> dict:
    from kb.jobs import backup as backup_mod
    from kb.store.rebuild import rebuild
    out = {}
    t0 = time.perf_counter()
    rebuild(user, embedder=emb)
    out["rebuild_s"] = round(time.perf_counter() - t0, 1)
    peak["after rebuild"] = _rss_mb()
    t0 = time.perf_counter()
    b = backup_mod.backup(user)
    out["backup_s"] = round(time.perf_counter() - t0, 1)
    peak["after backup"] = _rss_mb()
    t0 = time.perf_counter()
    backup_mod.restore(b["path"], "bench-restored", embedder=emb)
    out["restore_s"] = round(time.perf_counter() - t0, 1)
    peak["after restore"] = _rss_mb()
    from kb.store.layout import remove_user
    remove_user("bench-restored")                               # a locked restore has its own image and key
    return out


def markdown(r: dict) -> str:
    mb = lambda b: f"{b / 1e6:.1f} MB"
    sizes = [s["messages"] for s in r["stages"]]
    head = "| | " + " | ".join(f"{n:,} messages" for n in sizes) + " |\n|---|" + "---|" * len(sizes)
    row = lambda label, f: f"| {label} | " + " | ".join(f(s) for s in r["stages"]) + " |"
    lines = [f"# Scale benchmark — {r['started_at'][:16]}Z", "",
             f"{r['machine']} · embeddings {r.get('embedding_model')} · seed {r['seed']}"
             f"{' · ENCRYPTION ON (locked folder, D-060)' if r.get('locked') else ''}", "", "## Writing", "", head,
             row("entries", lambda s: f"{s['entries']:,}"),
             row("store a message (ingest)", lambda s: f"{s['ingest_ms_per_message']} ms"),
             row("take its facts", lambda s: f"{s['facts_ms_per_message']} ms"),
             row("compact (daily job): time · MB before → after",
                 lambda s: f"{s.get('compact_s', '—')} s · {s['compact_mb'][0]} → {s['compact_mb'][1]}" if 'compact_mb' in s else "—"),
             "", "## Reading (p50 / p95)", "", head]
    for q in r["stages"][0]["queries"]:
        lines.append(row(q, lambda s, q=q: f"{s['queries'][q]['p50_ms']} / {s['queries'][q]['p95_ms']} ms"))
    lines += ["", "## Disk", "", head]
    for k in r["stages"][-1]["disk_bytes"]:
        lines.append(row(k, lambda s, k=k: mb(s["disk_bytes"].get(k, 0))))
    lines += ["", "## Maintenance", "", head]
    for k, label in (("rebuild_s", "rebuild"), ("backup_s", "backup"), ("restore_s", "restore")):
        lines.append(row(label, lambda s, k=k: f"{s[k]} s" if k in s else "—"))
    lines += [row("memory (max, that session)", lambda s: f"{s['max_rss_mb']} MB"), "", "## Peak memory, in order", "",
              head]
    for k in r["stages"][-1].get("peak_memory_mb", {}):
        lines.append(row(k, lambda s, k=k: f"{s.get('peak_memory_mb', {}).get(k, '—')} MB"))
    lines.append("")
    if r.get("sessions"):
        lines += ["## Sessions", ""] + [f"- {x['from']:,} → {x['to']:,} messages: {x['started_at'][:16]}Z → "
                                        f"{(x.get('ended_at') or 'stopped')[:16]}" for x in r["sessions"]] + [""]
    return "\n".join(lines)


def compare(off: dict, on: dict, limit_pct: float = 10.0) -> str:
    """Encryption off against on (D-060), at the sizes both measured: each timing's change, and whether it is within
    the agreed limit (no more than `limit_pct` slower)."""
    a = {s["messages"]: s for s in off["stages"]}
    b = {s["messages"]: s for s in on["stages"]}
    lines = ["# Encryption off vs on (D-060)", "",
             f"Limit agreed in advance: no more than {limit_pct:g}% slower. Same seed ({off['seed']}), same machine "
             f"({off['machine']}).", ""]
    worst = []
    for n in sorted(set(a) & set(b)):
        x, y = a[n], b[n]
        rows = [("store a message (ingest)", x["ingest_ms_per_message"], y["ingest_ms_per_message"]),
                ("take its facts", x["facts_ms_per_message"], y["facts_ms_per_message"])]
        rows += [(f"{q} (p50)", x["queries"][q]["p50_ms"], y["queries"][q]["p50_ms"]) for q in x["queries"]]
        rows += [(f"{q} (p95)", x["queries"][q]["p95_ms"], y["queries"][q]["p95_ms"]) for q in x["queries"]]
        rows += [(k.replace("_s", ""), x[k] * 1000, y[k] * 1000) for k in ("rebuild_s", "backup_s", "restore_s")
                 if k in x and k in y]
        lines += [f"## {n:,} messages", "", "| | off | on | change | within limit |", "|---|---|---|---|---|"]
        for label, u, v in rows:
            if u < 1.0 and v < 1.0:                             # below a millisecond: noise, not a cost
                lines.append(f"| {label} | {u:.1f} ms | {v:.1f} ms | — | yes (under 1 ms) |")
                continue
            pct = (v - u) / u * 100 if u else 0.0
            ok = pct <= limit_pct
            worst.append((pct, label, n))
            fmt = (lambda t: f"{t / 1000:.1f} s") if label in ("rebuild", "backup", "restore") else (lambda t: f"{t:.1f} ms")
            lines.append(f"| {label} | {fmt(u)} | {fmt(v)} | {pct:+.1f}% | {'yes' if ok else '**NO**'} |")
        lines.append("")
    over = [w for w in worst if w[0] > limit_pct]
    lines.append(f"**{'Within the limit' if not over else f'{len(over)} over the limit'}.** "
                 + (f"Worst: {max(worst)[1]} {max(worst)[0]:+.1f}%." if worst else ""))
    return "\n".join(lines) + "\n"

