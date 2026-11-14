"""How consistent an AI is (D-048 item 4): the same messages sorted and their facts found several times, each run in
a fresh scratch memory, then compared. Never touches a real memory: the messages are copied from a source user
(default `samples`) into scratch users, which are deleted afterwards.

  sorting      for each message: keep or noise, and its kind — the share of messages decided the same in every run
  entries      the people, organisations … found (type + name) — how much any two runs agree (overlap / union)
  facts        (from, relation, to) by name — the same
  checks       results rejected by the code (repaired, given back), calls made, time taken

`kb tasks consistency --provider claude-code --messages 20 --runs 3`. A report is written to
quality/consistency/<time>-<provider>.json."""
import itertools
import json
import shutil
import time
import uuid

from pydantic import BaseModel, Field

from kb import config, timeutil
from kb.content import sources as src_mod
from kb.ingest.raw import RawItem
from kb.services.context import ctx
from kb.store.layout import user_root

PREFIX = "restore-check-consistency-"   # a scratch prefix: left out of the scheduler, the sweep and Operators


class Run(BaseModel):
    sorting: dict[str, str] = Field(default_factory=dict)    # message n → "keep:fact" | "noise"
    entries: list[str] = Field(default_factory=list)          # "person: dev patel"
    facts: list[str] = Field(default_factory=list)            # "dev patel —works_at→ rail co"
    entries_loose: list[str] = Field(default_factory=list)    # names without "the" / "(note)"
    facts_loose: list[str] = Field(default_factory=list)      # the same, and two-way links in either direction
    done: int = 0
    repaired: int = 0
    given_back: list[str] = Field(default_factory=list)
    calls: int = 0
    seconds: float = 0.0
    stopped: str | None = None


class Report(BaseModel):
    provider: str
    source_user: str
    messages: int
    runs: list[Run]
    sorting_same_every_run: float = 0.0       # share of messages decided the same (keep / noise and kind)
    keep_or_noise_same_every_run: float = 0.0
    entries_agreement: float = 0.0            # mean over pairs of runs: |A ∩ B| / |A ∪ B|
    facts_agreement: float = 0.0
    entries_agreement_loose: float = 0.0      # names compared without "the" or a note in brackets
    facts_agreement_loose: float = 0.0        # the same, and two-way links (related_to, knows …) either way round
    entries_in_every_run: int = 0
    entries_in_some_runs: int = 0
    facts_in_every_run: int = 0
    facts_in_some_runs: int = 0
    differing_messages: list[dict] = Field(default_factory=list)   # what each run decided, for the ones that differ
    created_at: str = ""
    path: str | None = None


def pick(source_user: str, n: int) -> list[RawItem]:
    """n messages from the source user, in a stable order, the channels taken in turn."""
    c = ctx(source_user)
    by: dict[str, list] = {}
    for _, s in src_mod.iter_all(c.cp):
        by.setdefault(s.channel, []).append(s)
    for v in by.values():
        v.sort(key=lambda s: (s.received_at, s.id))
    out, lists = [], [by[k] for k in sorted(by)]
    for row in itertools.zip_longest(*lists):
        out += [s for s in row if s is not None]
    return [RawItem(channel=s.channel, text=s.text, received_at=s.received_at, context_ref=s.context_ref,
                    author=s.author, participants=s.participants) for s in out[:n]]


def _collect(user_id: str, texts: dict[str, str]) -> Run:
    from kb.store import nodes
    c = ctx(user_id)
    r = Run()
    for _, s in src_mod.iter_all(c.cp):
        k = texts.get(s.text)
        if k is None:
            continue
        cl = s.classification
        r.sorting[k] = ("noise" if s.noise or (cl and not cl.relevant) else f"keep:{cl.kind}") if cl else "not sorted"
    names, ents = {}, []
    for p in nodes.iter_node_paths(c.kp):
        e = nodes._read(p)
        if e.tombstone:
            continue
        names[e.id] = e.name.strip().lower()
        ents.append(e)
    r.entries = sorted({f"{e.type}: {names[e.id]}" for e in ents})
    r.facts = sorted({f"{names.get(l.from_id, '?')} —{l.type}→ {names.get(l.to_id, '?')}"
                      for e in ents for l in e.links if l.from_id == e.id and l.status.value != "retracted"})
    short = {i: _loose(n) for i, n in names.items()}
    r.entries_loose = sorted({f"{e.type}: {short[e.id]}" for e in ents})
    loose = set()
    for e in ents:
        for l in e.links:
            if l.from_id != e.id or l.status.value == "retracted":
                continue
            a, b = short.get(l.from_id, "?"), short.get(l.to_id, "?")
            if l.type in TWO_WAY:
                a, b = sorted((a, b))
            loose.add(f"{a} —{l.type}→ {b}")
    r.facts_loose = sorted(loose)
    return r


TWO_WAY = {"related_to", "knows", "encountered", "same_person"}   # true either way round, for comparing


def _loose(name: str) -> str:
    from kb.store.names import variants
    v = variants(name)
    return min(v, key=len) if v else name


def _jaccard(sets: list[set]) -> float:
    pairs = list(itertools.combinations(sets, 2))
    if not pairs:
        return 1.0
    return round(sum((len(a & b) / len(a | b)) if (a | b) else 1.0 for a, b in pairs) / len(pairs), 3)


def run(provider: str, messages: int = 20, runs: int = 3, source_user: str = "samples", keep: bool = False,
        progress=lambda msg: None) -> Report:
    from kb.services import context
    from kb.services.ingest import ingest
    from kb.store.users import init_user
    from kb.tasks import server
    items = pick(source_user, messages)
    texts = {it.text: str(i + 1) for i, it in enumerate(items)}
    out = Report(provider=provider, source_user=source_user, messages=len(items), runs=[],
                 created_at=timeutil.iso(timeutil.now_utc()))
    for i in range(runs):
        uid = f"{PREFIX}{i + 1}-{uuid.uuid4().hex[:6]}"
        progress(f"run {i + 1} of {runs}: {len(items)} messages into scratch memory {uid}")
        init_user(uid, embedder=context.embedder())
        try:
            t0 = time.perf_counter()
            ingest(uid, items)
            w = server.work_until_empty(uid, provider, force=True, limit=50)
            r = _collect(uid, texts)
            r.done, r.repaired, r.given_back, r.calls, r.stopped = w.done, w.repaired, w.given_back, w.calls, w.stopped
            r.seconds = round(time.perf_counter() - t0, 1)
            out.runs.append(r)
            progress(f"run {i + 1}: {w.done} tasks, {w.calls} calls, {r.seconds}s"
                     + (f", stopped: {w.stopped}" if w.stopped else ""))
            if w.stopped:
                break
        finally:
            if not keep:
                shutil.rmtree(user_root(uid), ignore_errors=True)
    if not out.runs:
        return out
    keys = sorted(texts.values(), key=int)
    same = [k for k in keys if len({r.sorting.get(k) for r in out.runs}) == 1]
    yn = [k for k in keys if len({(r.sorting.get(k) or "").split(":")[0] for r in out.runs}) == 1]
    out.sorting_same_every_run = round(len(same) / len(keys), 3) if keys else 1.0
    out.keep_or_noise_same_every_run = round(len(yn) / len(keys), 3) if keys else 1.0
    out.differing_messages = [{"message": k, "text": next(t for t, n in texts.items() if n == k)[:160],
                               "decided": [r.sorting.get(k) for r in out.runs]} for k in keys if k not in same]
    es, fs = [set(r.entries) for r in out.runs], [set(r.facts) for r in out.runs]
    out.entries_agreement, out.facts_agreement = _jaccard(es), _jaccard(fs)
    out.entries_agreement_loose = _jaccard([set(r.entries_loose) for r in out.runs])
    out.facts_agreement_loose = _jaccard([set(r.facts_loose) for r in out.runs])
    out.entries_in_every_run, out.entries_in_some_runs = len(set.intersection(*es)), len(set.union(*es))
    out.facts_in_every_run, out.facts_in_some_runs = len(set.intersection(*fs)), len(set.union(*fs))
    d = config.ROOT / "quality" / "consistency"
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"{out.created_at[:19].replace(':', '')}-{provider}.json"
    out.path = str(p)
    p.write_text(json.dumps(out.model_dump(), indent=1, ensure_ascii=False))
    return out
