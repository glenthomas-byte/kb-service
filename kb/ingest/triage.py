"""Triage as an AI task (plan 3.4, D-022): is a new message worth remembering, what kind, which domain, who is in it.

The caller's AI does the thinking; this module builds the task input, checks the result (code, not trust) and
applies it: relevant → content/staged/, otherwise → archive as noise. A typed note gets its own task, handed back
in the reply; bulk imports are grouped up to `llm_tasks.triage_batch_size` messages per task and wait in the queue.

Knowledge is only read here, in the ingest layer (names, entity vectors, nodes) — content never reads it (D-019)."""
from datetime import datetime, timedelta, timezone

from kb import config, timeutil, trace
from kb.content import sources as src_mod
from kb.content.layout import ContentPaths
from kb.content.store import ContentCommitSet, commit_content, load_manifest
from kb.schema.models import Classification, ContentManifest, Source, SourceMention
from kb.services.context import ctx, embedder
from kb.store import files, names, nodes
from kb.store.vectors import EntityVectors
from kb.tasks import kinds as kinds_mod
from kb.tasks import queue
from kb.tasks.models import LLMTask

KIND = "triage"
TEXT_MAX = 12_000
THREAD_MAX, THREAD_CHARS = 3, 1_000
CANDIDATES_MAX = 50
VECTOR_K, VECTOR_MIN = 10, 0.6
DOMAINS_MAX = 100
BASE_DOMAINS = ["personal", "business"]

_ITEM = {
    "type": "object", "additionalProperties": False,
    "required": ["source_id", "relevant", "kind", "domain", "mentions", "priority", "reason"],
    "properties": {
        "source_id": {"type": "string"},
        "relevant": {"type": "boolean", "description": "states or implies at least one lasting fact"},
        "kind": {"enum": ["fact", "rule", "sql", "process", "schedule", "noise"]},
        "domain": {"type": "string", "minLength": 1, "maxLength": 80},
        "mentions": {"type": "array", "items": {"type": "string"}, "maxItems": CANDIDATES_MAX,
                     "description": "ids from this item's candidates only"},
        "priority": {"enum": ["high", "normal", "low"]},
        "reason": {"type": "string", "maxLength": 300},
    },
}
OUTPUT_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["items"],
                 "properties": {"items": {"type": "array", "minItems": 1, "items": _ITEM}}}


def batch_size() -> int:
    return max(1, int(config.get("llm_tasks", "triage_batch_size", default=10)))


# ---------------------------------------------------------------- task input
def _entity_card(e) -> dict:
    return {"id": e.id, "type": e.type, "name": e.name, "aliases": e.aliases[:10],
            "label": (e.summary or e.name).replace("\n", " ")[:80]}


def _me(c) -> dict | None:
    """The user's own entry: the one person known as "me", if there is exactly one."""
    hits = [h for h in names.lookup(c.kp, "me", {"person"}, c.split)]
    if len({h.id for h in hits}) != 1:
        return None
    try:
        e = nodes.load_node(c.kp, hits[0].id)
    except nodes.NodeNotFound:
        return None
    return {"id": e.id, "name": e.name}


def _thread(cp: ContentPaths, s: Source) -> list[dict]:
    """Up to THREAD_MAX earlier messages of the same thread (source index lookup, no scan)."""
    earlier = [i for i in src_mod.thread(cp, s.channel, s.context_ref) if i < s.id][-THREAD_MAX:]
    out = []
    for i in earlier:
        try:
            t = src_mod.load(cp, i)
        except KeyError:
            continue
        out.append({"source_id": t.id, "received_at": timeutil.iso(t.received_at),
                    "author": t.author.model_dump(exclude_none=True) if t.author else None,
                    "text": t.text[:THREAD_CHARS]})
    return out


def _candidates(c, s: Source, vector, vec: EntityVectors) -> list[dict]:
    """The known entities the message may be about: its mentions, then meaning-search hits on its text."""
    ids = list(dict.fromkeys(m.entity_id for m in s.mentions))
    ids += [eid for _t, eid, score in vec.search(vector, k=VECTOR_K) if score >= VECTOR_MIN and eid not in ids]
    out, seen = [], set()
    for eid in ids:
        if len(out) >= CANDIDATES_MAX:
            break
        try:
            e = nodes.load_node(c.kp, eid)
        except nodes.NodeNotFound:
            continue
        if e.tombstone or e.id in seen:
            continue
        seen.add(e.id)
        out.append(_entity_card(e))
    return out


def build_input(user_id: str, sources: list[Source]) -> dict:
    c = ctx(user_id)
    emb = embedder()
    vec = EntityVectors(c.kp.vectors, emb.model_name, emb.dimensions)
    vectors = emb.embed([s.text[:2000] for s in sources])
    domains = list(dict.fromkeys([*BASE_DOMAINS, *load_manifest(c.cp).domains]))
    items = []
    for s, v in zip(sources, vectors):
        items.append({
            "source": {"id": s.id, "channel": s.channel, "received_at": timeutil.iso(s.received_at),
                       "author": s.author.model_dump(exclude_none=True) if s.author else None,
                       "participants": [p.model_dump(exclude_none=True) for p in s.participants[:20]],
                       "text": s.text[:TEXT_MAX], "truncated": len(s.text) > TEXT_MAX},
            "thread": _thread(c.cp, s),
            "candidates": _candidates(c, s, v, vec),
        })
    return {"me": _me(c), "domains": domains, "items": items}


def create_tasks(user_id: str, sources: list[Source], interactive: bool) -> list[LLMTask]:
    """One task per source when a person typed it (claimed for the caller), else batches left waiting."""
    if not sources:
        return []
    size = 1 if interactive else batch_size()
    with trace.step("tasks", f"create triage task(s) for {len(sources)} message(s)", interactive=interactive) as st:
        made = [queue.create(user_id, KIND, build_input(user_id, sources[i:i + size]),
                             parent_ref={"source_ids": [s.id for s in sources[i:i + size]]})
                for i in range(0, len(sources), size)]
        if interactive:
            made = queue.claim(user_id, task_ids=[t.id for t in made], limit=len(made), executor="client")
        st["output"] = [{"task_id": t.id, "sources": t.parent_ref["source_ids"],
                         "candidates": sum(len(i["candidates"]) for i in t.input["items"])} for t in made]
        st["summary"] = f"{len(made)} task(s), {'handed to the caller' if interactive else 'waiting in the queue'}"
    return made


# ---------------------------------------------------------------- checks (code, not trust)
def validate(result: dict, task: LLMTask) -> list[str]:
    errors = []
    want = {i["source"]["id"]: {c["id"] for c in i["candidates"]} for i in task.input["items"]}
    got = [r["source_id"] for r in result["items"]]
    if sorted(got) != sorted(want):
        missing, extra = set(want) - set(got), set(got) - set(want)
        dup = {g for g in got if got.count(g) > 1}
        errors.append("items must cover each input source exactly once"
                      + (f"; missing {sorted(missing)}" if missing else "") + (f"; unknown {sorted(extra)}" if extra
                      else "") + (f"; repeated {sorted(dup)}" if dup else ""))
    for r in result["items"]:
        sid = r["source_id"]
        if sid in want:
            invented = [m for m in r["mentions"] if m not in want[sid]]
            if invented:
                errors.append(f"{sid}: mentions {invented} are not in this item's candidates (use only listed ids)")
        if r["kind"] == "noise" and r["relevant"]:
            errors.append(f"{sid}: kind noise must have relevant=false")
        if not r["domain"].strip():
            errors.append(f"{sid}: domain is empty")
    return errors


# ---------------------------------------------------------------- on done
def on_done(user_id: str, task: LLMTask) -> list[LLMTask]:
    c = ctx(user_id)
    put, skipped, new_domains = [], [], []
    with trace.step("content", "apply triage", task_id=task.id) as st:
        for r in task.result["items"]:
            try:
                s = src_mod.load(c.cp, r["source_id"])
            except KeyError:
                skipped.append({"source_id": r["source_id"], "why": "no longer stored"})
                continue
            if s.tier == "archive":
                skipped.append({"source_id": s.id, "why": "already archived"})
                continue
            cl = Classification(relevant=r["relevant"], kind=r["kind"], domain=r["domain"], mentions=r["mentions"],
                                priority=r["priority"], prompt_version=task.prompt_version,
                                model=task.model or "unknown", executor=task.executor)
            have = {m.entity_id for m in s.mentions}
            mentions = [*s.mentions, *(SourceMention(entity_id=m, how="triage") for m in r["mentions"]
                                       if m not in have)]
            upd = {"classification": cl, "priority": r["priority"], "mentions": mentions}
            upd.update({"tier": "staged"} if r["relevant"] else {"tier": "archive", "noise": True})
            put.append(s.model_copy(update=upd))
            if cl.relevant:                        # only kept messages teach domains
                new_domains.append(cl.domain)
        if put:
            commit_content(ContentCommitSet(user_id=user_id, reason=f"triage {task.id}", by="auto",
                                            sources_put=put), embedder=embedder())
            remember_domains(c.cp, new_domains)
        st["output"] = {"staged": [s.id for s in put if s.tier == "staged"],
                        "noise": [s.id for s in put if s.tier == "archive"], "skipped": skipped}
        st["summary"] = (f"{sum(s.tier == 'staged' for s in put)} kept, {sum(s.tier == 'archive' for s in put)} "
                         f"noise, {len(skipped)} skipped")
    kept = [s for s in put if s.tier == "staged"]
    if not kept:
        return []
    from kb.extract import extract
    return extract.create_tasks(user_id, kept)     # follow-ups: find the facts in each kept message


def remember_domains(cp: ContentPaths, domains: list[str]) -> None:
    with files.UserLock(cp.root):
        m = files.read_json(cp.manifest, ContentManifest)
        known = [d for d in dict.fromkeys([*m.domains, *domains]) if d not in BASE_DOMAINS]
        if known != m.domains:
            m.domains = known[:DOMAINS_MAX]
            files.write_json(cp.manifest, m)


# ---------------------------------------------------------------- no AI available (untriaged_policy)
def stage_overdue(user_id: str, now=None) -> list[str]:
    """With `tiers.untriaged_policy: stage`, inbox items older than inbox_max_age_minutes move on unsorted, so
    extraction can still reach them. With `wait` (default) nothing moves. Called by the sweep."""
    if config.get("tiers", "untriaged_policy", default="wait") != "stage":
        return []
    c = ctx(user_id)
    now = now or timeutil.now_utc()
    cutoff = now - timedelta(minutes=int(config.get("tiers", "inbox_max_age_minutes", default=120)))
    due = []
    for p in sorted(c.cp.inbox.glob("*.json")):                # the inbox is the small, short-lived tier
        s = src_mod.read_file(p)
        arrived = s.ingested_at or datetime.fromtimestamp(p.stat().st_mtime, timezone.utc)
        if arrived < cutoff:
            due.append(s.model_copy(update={"tier": "staged"}))
    if due:
        commit_content(ContentCommitSet(user_id=user_id, reason="untriaged: moved on unsorted", by="job",
                                        sources_put=due), embedder=embedder())
    return [s.id for s in due]


kinds_mod.register(kinds_mod.Kind(name=KIND, output_schema=OUTPUT_SCHEMA, validate=validate, on_done=on_done))
