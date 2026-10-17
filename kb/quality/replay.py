"""Quality runs by replay (plan 9.3, D-035 item 2): the set's messages go through the real pipeline in a scratch
user, and every AI step is answered from a recording — no AI, the same answers every time — so what changes between
runs is the code.

  1 a scratch user `quality-<set>-<time>` with the owner's own entry; the clock reads the set's date
  2 each message stored in date order; each AI task it starts is answered from the recording (ids translated to the
    new ones by what they stood for); a task with no recorded answer is given back and reported as a gap
  3 the message checks; then each question: retrieve (code) → the recorded answer, its citations translated (one that
    is no longer in the material is dropped and reported) → recorded through record_answer → key points, citations
  4 each correction: its first question, the operations (@refs resolved), the checks after it, its later questions
  5 the scratch user is removed (unless kept for inspection)"""
import json
import re
import shutil
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from kb import timeutil
from kb.quality import checks as checks_mod
from kb.quality import record as record_mod
from kb.quality import samples as samples_mod
from kb.quality.expect import Correction, ExpectationSet, FactPattern, Name, Question
from kb.services.errors import KbError

UUID = record_mod.UUID
MAX_ROUNDS = 200


class RunOut(BaseModel):
    set: str
    mode: str = "replay"
    user: str
    as_of: str
    started_at: str
    seconds: float = 0
    results: list[checks_mod.Result] = Field(default_factory=list)
    gaps: list[str] = Field(default_factory=list)              # AI tasks with no recorded answer, refused answers
    input_changed: list[str] = Field(default_factory=list)     # tasks whose input differs from the recording's
    tasks: dict[str, int] = Field(default_factory=dict)        # AI tasks answered, per kind
    usage: dict[str, int] = Field(default_factory=dict)        # tokens of the recorded answers used
    messages: int = 0
    held: int = 0                                              # items waiting for the owner after the messages
    unconfirmed: int = 0                                       # claims waiting after the messages
    stored_facts: int = 0
    answers: dict[str, str] = Field(default_factory=dict)      # question id → the answer text used


# ---------------------------------------------------------------- ids: old (recording) → new (this run)
class Translator:
    def __init__(self, rec: record_mod.Recording, user_id: str, as_of):
        self.rec, self.user_id, self.as_of = rec, user_id, as_of
        self.titles: dict[str, str] = {}                      # message title → new source id
        self._snap: checks_mod.Snapshot | None = None
        self.prefer: set[str] = set()                         # ids the current task offered (candidates)

    def dirty(self):
        self._snap = None

    @property
    def snap(self) -> checks_mod.Snapshot:
        if self._snap is None:
            self._snap = checks_mod.Snapshot.take(self.user_id, self.as_of, self.titles)
        return self._snap

    def _entry(self, label: dict) -> str | None:
        """By any name the entry had when recorded (it may have been renamed later in that run); an entry the task
        offered as a candidate first — the AI could only have meant one of those."""
        name, typ = label.get("name", "").lower(), label.get("type")
        names = {x.lower() for x in (label.get("names") or [label.get("name", "")])}
        has = lambda e: bool(names & {x.lower() for x in self.snap._names(e)})
        cands = [e for e in self.snap.live() if has(e)]
        cands = cands or [self.snap.entities[self.snap.canon[e.id]] for e in self.snap.entities.values() if has(e)]
        if not cands:
            return None
        cands.sort(key=lambda e: (e.id not in self.prefer, e.type != typ, e.name.lower() != name, e.created_at))
        return cands[0].id

    def new_id(self, old: str) -> str:
        lab = self.rec.ids.get(old)
        if not lab:
            return old
        w = lab["what"]
        if w == "message":
            if lab.get("title") in self.titles:
                return self.titles[lab["title"]]
            if lab.get("text"):                               # e.g. the owner's words from a correction
                from kb.content import sources as src_mod
                from kb.content.layout import ContentPaths
                for _, src in src_mod.iter_all(ContentPaths.for_user(self.user_id)):
                    if " ".join((src.text or "").split()).startswith(lab["text"]):
                        return src.id
            return old
        if w == "entry":
            return self._entry(lab) or old
        s = self.snap
        if w == "fact":
            for l in s.links.values():
                a, b = s.entities.get(s.canon.get(l.from_id, "")), s.entities.get(s.canon.get(l.to_id, ""))
                if a and b and l.type == lab["type"] and lab["from"] in s._names(a) and lab["to"] in s._names(b):
                    return l.id
        if w == "event":
            for ev in s.events:
                if ev.occurred_on == lab["date"] and ev.kind == lab["kind"]:
                    return ev.id
        if w == "schedule":
            from kb.services.context import ctx
            from kb.timeline import series as series_mod
            for x in series_mod.all_series(ctx(self.user_id).kp):
                if (x.title or "") == lab["title"] and x.rule == lab["rule"]:
                    return x.id
        return old

    def translate(self, obj: Any) -> Any:
        if isinstance(obj, str):
            return UUID.sub(lambda m: self.new_id(m.group(0)), obj)
        if isinstance(obj, dict):
            return {k: self.translate(v) for k, v in obj.items()}
        if isinstance(obj, list):
            return [self.translate(v) for v in obj]
        return obj


# ---------------------------------------------------------------- answering AI tasks from the recording
class Replayer:
    def __init__(self, s: ExpectationSet, rec: record_mod.Recording, user_id: str, out: RunOut, as_of):
        self.s, self.rec, self.user_id, self.out = s, rec, user_id, out
        self.tr = Translator(rec, user_id, as_of)
        self.by_source: dict[str, str] = {}                   # new source id → title
        self.ext_titles: dict[str, str] = {}                  # external id → title
        self.given_up: set[str] = set()
        self.tasks: Counter = Counter()
        self.usage: Counter = Counter()

    def _title(self, source_id: str) -> str | None:
        return self.by_source.get(source_id)

    def _use(self, key: str) -> record_mod.Answer | None:
        a = self.rec.answers.get(key)
        if a and a.usage:
            self.usage.update(a.usage)
        return a

    def answer_for(self, t) -> tuple[dict | None, str | None, record_mod.Answer | None]:
        """(result, gap reason, the recorded answer used)."""
        self.tr.prefer = set(UUID.findall(json.dumps(t.input.get("candidates", []))) +
                             UUID.findall(json.dumps([it.get("candidates", []) for it in t.input.get("items", [])])))
        if t.kind == "triage":
            items, used = [], None
            for it in t.input.get("items", []):
                sid = (it.get("source") or {}).get("id")
                a = self._use(f"triage:{self._title(sid)}")
                if a is None:
                    return None, f"triage of {self._title(sid) or sid}: no recorded answer", None
                item = {**self.tr.translate(a.result), "source_id": sid}
                allowed = {c.get("id") for c in it.get("candidates", [])}
                kept = [m for m in item.get("mentions", []) if m in allowed]
                if len(kept) < len(item.get("mentions", [])):      # this run offered other candidates
                    self.out.input_changed.append(f"{a.key} (mentions not offered this time dropped)")
                items.append({**item, "mentions": kept})
                used = a
            return {"items": items}, None, used
        if t.kind == "extract":
            title = self._title((t.parent_ref.get("source_ids") or [""])[0])
            a = self._use(f"extract:{title}")
            return (self.tr.translate(a.result), None, a) if a else (None, f"extract of {title}: no recorded answer",
                                                                     None)
        if t.kind == "dedupe":
            title = self._title((t.parent_ref.get("source_ids") or [""])[0])
            verdicts, used = [], None
            for p in t.input.get("pairs", []):
                a = self._use(f"dedupe:{title}:{p['new'].get('name')}|{p['known'].get('name')}")
                if a is None:
                    self.out.gaps.append(f"duplicate check {title}: {p['new'].get('name')} ~ "
                                         f"{p['known'].get('name')}: no recorded verdict (answered 'unsure')")
                    verdicts.append({"pair_id": p["pair_id"], "verdict": "unsure", "confidence": 0.5,
                                     "reason": "no recorded verdict in the quality recording"})
                else:
                    verdicts.append({**a.result, "pair_id": p["pair_id"]})
                    used = a
            return {"verdicts": verdicts}, None, used
        key = {"decompose": f"decompose:{t.input.get('question', '')}",
               "compose": f"compose:{t.input.get('question', '')}",
               "classify_correction": f"classify_correction:{t.input.get('text') or t.input.get('owner_said', '')}"
               }.get(t.kind, f"{t.kind}:{self._title((t.parent_ref.get('source_ids') or [''])[0])}")
        a = self._use(key)
        return (self.tr.translate(a.result), None, a) if a else (None, f"{key}: no recorded answer", None)

    def do(self, tasks: list) -> None:
        from kb.services import tasks as task_svc
        from kb.tasks import queue
        pending, rounds = list(tasks), 0
        while rounds < MAX_ROUNDS:
            rounds += 1
            if not pending:
                pending = [t for t in queue.claim(self.user_id, limit=20) if t.id not in self.given_up]
                if not pending:
                    break
            t = pending.pop(0)
            if t.id in self.given_up:
                continue
            result, gap, used = self.answer_for(t)
            if result is None:
                self.out.gaps.append(gap)
                self.given_up.add(t.id)
                queue.release(self.user_id, t.id)
                continue
            if used is not None and used.kind != "answer":
                lab = record_mod.Labeller(self.user_id, self.ext_titles)
                if record_mod.digest(t.input, lab) != used.digest:
                    self.out.input_changed.append(used.key)
            try:
                o = task_svc.submit_task(self.user_id, t.id, result, model=used.model if used else None,
                                         usage=used.usage if used else None)
            except KbError as e:
                self.out.gaps.append(f"{t.kind} {used.key if used else t.id}: recorded answer refused: "
                                     f"{e.message[:200]}")
                self.given_up.add(t.id)
                queue.release(self.user_id, t.id)
                continue
            self.tasks[t.kind] += 1
            self.tr.dirty()
            pending += [x for x in o.follow_up_tasks if x.id not in self.given_up]
        for t in queue.claim(self.user_id, limit=100):       # anything still waiting goes back untouched
            queue.release(self.user_id, t.id)


# ---------------------------------------------------------------- questions and corrections
def _cite_ok(c: str, m, snap: checks_mod.Snapshot) -> bool:
    if c.startswith("message "):
        sid = snap.sources.get(c[len("message "):].strip())
        return bool(sid) and (any(p.source_id == sid for p in m.passages) or
                              any(sid in f.source_ids for f in m.facts))
    ids = {l.id for l in snap.find_links(FactPattern.parse(c))}
    return bool(ids & {f.id for f in m.facts})


def ask(r: Replayer, q: Question, after: bool, out: RunOut) -> str | None:
    """Retrieve, then record the recorded answer; returns the answer id."""
    from kb.retrieve.answers import record_answer
    from kb.retrieve.retrieve import retrieve
    scope = q.id
    add = lambda kind, text, ok, detail="": out.results.append(checks_mod.Result(
        id=f"{scope} · {kind} · {text}", scope=scope, kind=kind, ok=ok, detail=detail, domain=q.domain))
    m = retrieve(r.user_id, q.plan)
    rec = r.rec.answers.get(f"answer:{q.question}")
    if rec is None or not rec.result.get("answers"):
        add("answered", "a recorded answer", False, "no recorded answer — a live run is needed")
        return None
    pick = rec.result["answers"][-1 if after else 0]
    text = pick["answer"]
    out.answers[q.id] = text
    r.tr.dirty()
    outside = {c for c in pick.get("cited", []) if r.rec.ids.get(c.split(":")[0], {}).get("what") == "message"
               and r.rec.ids[c.split(":")[0]].get("title")              # titled, but of another set in the same run
               and r.rec.ids[c.split(":")[0]]["title"] not in r.tr.titles}
    cited = list(dict.fromkeys(r.tr.translate([c for c in pick.get("cited", []) if c not in outside])))
    citable = m.citable()
    kept, lost = [c for c in cited if c in citable], [c for c in cited if c not in citable]
    add("citations", "the cited items are in the material", not lost,
        f"{len(kept)} kept" + (f", {len(lost)} no longer found" if lost else ""))
    answer_id = None
    try:
        a = record_answer(r.user_id, m.material_id, text, kept, pick.get("confidence") or 0.5,
                          pick.get("needs_clarification"), model="recorded")
        answer_id = a.answer_id
    except KbError as e:
        add("recorded", "the answer is accepted", False, e.message[:200])
    for k in q.must_say:
        add("say", k, checks_mod._any(text, k), "")
    for k in q.must_not_say:
        add("not_say", k, not checks_mod._any(text, k), "")
    snap = checks_mod.Snapshot.take(r.user_id, r.tr.as_of, r.tr.titles)
    for c in q.must_cite:
        add("cite", c, _cite_ok(c, m, snap), "in the material" if _cite_ok(c, m, snap) else "not in the material")
    return answer_id


_REF = re.compile(r"^@(fact|from|event)?\s*(.+)$")


def resolve_refs(obj: Any, snap: checks_mod.Snapshot, problems: list[str]) -> Any:
    if isinstance(obj, dict):
        return {k: resolve_refs(v, snap, problems) for k, v in obj.items()}
    if isinstance(obj, list):
        return [resolve_refs(v, snap, problems) for v in obj]
    if not (isinstance(obj, str) and obj.startswith("@")):
        return obj
    m = _REF.match(obj)
    kind, rest = m[1], m[2].strip()
    if kind in ("fact", "from"):
        links = snap.find_links(FactPattern.parse(rest).model_copy(update={"status": "any"}))
        links = sorted(links, key=lambda l: l.status == "retracted")
        if not links:
            problems.append(f"{obj}: no such fact")
            return obj
        return links[0].id if kind == "fact" else snap.canon.get(links[0].from_id, links[0].from_id)
    if kind == "event":
        date, _, k = rest.partition(" ")
        evs = [e for e in snap.events if (e.occurred_on or "").startswith(date) and (k.strip() in ("", "*") or
                                                                                   e.kind == k.strip())]
        if not evs:
            problems.append(f"{obj}: no such event")
            return obj
        return evs[0].id
    ids = snap.resolve_main(Name.parse(rest))
    if not ids:
        problems.append(f"{obj}: no such entry")
        return obj
    if len(ids) > 1:
        problems.append(f"{obj}: {len(ids)} entries answer to this name; the first was used")
    return sorted(ids)[0]


def correction(r: Replayer, c: Correction, questions: dict[str, Question], out: RunOut) -> None:
    from kb.services.review import correct
    aid = ask(r, questions[c.ask_first], False, out) if c.ask_first else None
    snap = checks_mod.Snapshot.take(r.user_id, r.tr.as_of, r.tr.titles)
    problems: list[str] = []
    ops = resolve_refs(c.operations, snap, problems)
    add = lambda kind, text, ok, detail="": out.results.append(checks_mod.Result(
        id=f"{c.id} · {kind} · {text}", scope=c.id, kind=kind, ok=ok, detail=detail, domain=c.domain))
    try:
        correct(r.user_id, c.owner_said, answer_id=aid, changes={"operations": ops})
        add("applied", "the correction is applied", not problems, "; ".join(problems) or "applied")
    except KbError as e:
        add("applied", "the correction is applied", False, (e.message + ("; " + "; ".join(problems)
                                                                          if problems else ""))[:300])
    r.tr.dirty()
    snap = checks_mod.Snapshot.take(r.user_id, r.tr.as_of, r.tr.titles)
    out.results += checks_mod.run(c.then, snap, c.id, c.domain)
    for qid in c.ask_after:
        ask(r, questions[qid], True, out)


# ---------------------------------------------------------------- the run
def _scratch_user(s: ExpectationSet, emb, uid: str | None = None) -> str:
    from kb.ids import uuid7
    from kb.schema.models import Entity
    from kb.store.commit import CommitSet, commit
    from kb.store.users import init_user
    uid = uid or f"quality-{re.sub(r'[^a-z0-9_-]', '-', s.set.lower())}-{datetime.now(timezone.utc):%Y%m%d%H%M%S%f}"[:64]
    init_user(uid, embedder=emb)
    now = timeutil.now_utc()
    me = Entity(id=uuid7(), type="person", name=s.owner, aliases=["me"], schema_version="0", created_at=now,
                updated_at=now)
    commit(CommitSet(user_id=uid, reason="the owner's own entry", by="user", entities_upsert=[me]), embedder=emb)
    return uid


def run(s: ExpectationSet, rec: record_mod.Recording, *, keep_user: bool = False, embedder=None) -> RunOut:
    from datetime import date
    from kb.ingest.raw import RawItem
    from kb.services import context
    from kb.services.ingest import ingest
    from kb.store.layout import user_root
    emb = embedder or context.embedder()
    as_of = date.fromisoformat(s.as_of)
    started = time.monotonic()
    with timeutil.shifted(datetime(as_of.year, as_of.month, as_of.day, 18, 0, tzinfo=timezone.utc)):
        uid = _scratch_user(s, emb)
        out = RunOut(set=s.set, user=uid, as_of=s.as_of, started_at=timeutil.iso(datetime.now(timezone.utc)))
        r = Replayer(s, rec, uid, out, as_of)
        try:
            items = samples_mod.load(s.path.parent / s.messages_file)
            r.ext_titles = {i["external_id"]: i["title"] for i in items}
            for it in items:
                got = ingest(uid, [RawItem(channel=it["channel"], text=it["text"], external_id=it["external_id"],
                                           context_ref=it.get("context_ref"),
                                           received_at=datetime.fromisoformat(it["received_at"]))], interactive=True)
                sid = got.items[0].source_id
                r.by_source[sid], r.tr.titles[it["title"]] = it["title"], sid
                r.tr.dirty()
                r.do(got.tasks)
            out.messages = len(items)
            snap = checks_mod.Snapshot.take(uid, as_of, r.tr.titles)
            for title, c in s.messages.items():
                out.results += checks_mod.run(c, snap, title, s.domain)
            _load_numbers(uid, snap, out)
            questions = {q.id: q for q in s.questions}
            later = {q for c in s.corrections for q in [c.ask_first, *c.ask_after] if q}
            for q in s.questions:
                if q.id not in later and not q.by_hand:
                    ask(r, q, False, out)
            for c in s.corrections:
                correction(r, c, questions, out)
        finally:
            out.tasks, out.usage = dict(r.tasks), dict(r.usage)
            out.seconds = round(time.monotonic() - started, 1)
            if not keep_user:
                shutil.rmtree(user_root(uid), ignore_errors=True)
    return out


def _load_numbers(uid: str, snap: checks_mod.Snapshot, out: RunOut) -> None:
    from kb.services.review import pending, unconfirmed
    out.held = len(pending(uid).proposals)
    out.unconfirmed = len(unconfirmed(uid).proposals)
    out.stored_facts = sum(1 for l in snap.links.values() if l.status != "retracted")


def run_files(set_file: str | Path, recording_file: str | Path | None = None, **kw) -> RunOut:
    from kb.quality import expect
    s = expect.load(set_file)
    rec = record_mod.load(recording_file or Path(set_file).with_suffix(".recording.json"))
    return run(s, rec, **kw)
