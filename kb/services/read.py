"""Read services (plan 2.5): find, get_node, schema_get. Live on Phase 1 data."""
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from kb import timeutil, trace
from kb.schema import registry
from kb.schema.models import EncounterSummary, Entity, Event, Link, dump
from kb.services.context import ctx, embedder
from kb.services.errors import KbError, not_found
from kb.store import events as events_mod
from kb.store import links as links_mod
from kb.store import names, nodes
from kb.store.vectors import EntityVectors

MIN_HITS_BEFORE_VECTORS = 3
VECTOR_MIN_SCORE = 0.6


# ---------------------------------------------------------------- find
class FindMatch(BaseModel):
    id: str
    type: str
    name: str
    score: float
    method: Literal["exact", "alias", "segment", "prefix", "fuzzy", "vector"]
    label: str


class FindOut(BaseModel):
    matches: list[FindMatch] = Field(default_factory=list)


def find(user_id: str, name: str, type: str | None = None, limit: int = 10, use_vectors: bool = True) -> FindOut:
    c = ctx(user_id)
    if type is not None and type not in c.schema.entity_types:
        raise KbError("validation", f"unknown entity type {type!r}", "call schema_get for the list of types")
    split = c.split
    found: dict[str, tuple[float, str]] = {}
    for eid, score, method in names.find_by_name(c.kp, name, type, split):
        found.setdefault(eid, (score, method))
    if use_vectors and len(found) < MIN_HITS_BEFORE_VECTORS:
        with trace.step("entity_vectors", "meaning search (fewer than 3 name matches)", query=name, type=type or "any",
                        min_score=VECTOR_MIN_SCORE) as st:
            emb = embedder()
            vec = EntityVectors(c.kp.vectors, emb.model_name, emb.dimensions)
            hits = vec.search(emb.embed([name])[0], k=limit, type_=type)
            for t, eid, score in hits:
                if score >= VECTOR_MIN_SCORE and eid not in found:
                    found[eid] = (round(score * 80, 1), "vector")
            st["output"] = [{"id": i, "type": t, "similarity": round(sc, 3), "kept": sc >= VECTOR_MIN_SCORE}
                            for t, i, sc in hits]
            st["summary"] = f"{sum(1 for *_, sc in hits if sc >= VECTOR_MIN_SCORE)} of {len(hits)} above {VECTOR_MIN_SCORE}"
    out = []
    from kb.services import key_reach
    r = key_reach.reach(c)                          # an app's contexts (D-057 step 4)
    for eid, (score, method) in sorted(found.items(), key=lambda kv: (-kv[1][0], kv[0]))[:limit]:
        try:
            e = nodes.load_node(c.kp, eid, follow_merges=False)
        except nodes.NodeNotFound:
            continue
        if e.tombstone or not r.entity(e.id, e.context):
            continue
        out.append(FindMatch(id=e.id, type=e.type, name=e.name, score=score, method=method,
                             label=(e.summary or e.name)[:80]))
    return FindOut(matches=out)


# ---------------------------------------------------------------- get_node
class ProvenanceSummary(BaseModel):
    source_count: int
    first_recorded: datetime | None = None
    last_recorded: datetime | None = None


class NodeOut(BaseModel):
    entity: dict                                    # Entity JSON with links filtered as requested
    redirected_from: str | None = None              # the id asked for, when it had been merged into this one
    encounter_summary: list[EncounterSummary] = Field(default_factory=list)
    recent_events: list[Event] = Field(default_factory=list)
    provenance_summary: ProvenanceSummary
    links_hidden: int = 0                           # closed / retracted / not-believed links left out
    names: dict[str, str] = Field(default_factory=dict)   # id → name of every entry its facts and events mention


def _keep(l: Link, include_closed: bool, as_of: datetime | None) -> bool:
    if as_of is not None:
        return links_mod.is_believed(l, as_of) and (include_closed or links_mod.is_current(l, as_of))
    return include_closed or links_mod.is_current(l)


def get_node(user_id: str, id: str, include_closed_links: bool = False, include_encounters: bool = True,
             as_of: datetime | None = None) -> NodeOut:
    c = ctx(user_id)
    if as_of is not None and as_of.tzinfo is None:
        raise KbError("validation", "as_of must include a timezone, e.g. 2026-06-01T00:00:00Z")
    try:
        e = nodes.load_node(c.kp, id)
    except nodes.NodeNotFound:
        raise not_found(f"entity {id}", "use find(name) to look up ids") from None
    except nodes.MergeCycle as ex:
        raise KbError("conflict", str(ex), "repair the merge chain with an explicit merge") from None
    gone = e.free_attributes.get("_removed") if e.tombstone and not e.merged_into else None
    if gone:                                        # removed by the owner (Phase 13): out of memory
        raise KbError("not_found", f"{e.name} was removed on {gone['at'][:10]}",
                      f"undo_proposal {gone.get('proposal_id')} brings it back" if gone.get("proposal_id") else None)
    from kb.services import key_reach
    r = key_reach.reach(c)                          # an app's contexts (D-057 step 4): outside reads as not there
    if not r.entity(e.id, e.context):
        raise not_found(f"entity {id}", "use find(name) to look up ids")
    with trace.step("graph", "read the entity's facts and filter them", id=e.id,
                    include_closed=include_closed_links, as_of=as_of) as st:
        kept = [l for l in e.links if _keep(l, include_closed_links, as_of) and r.link(l)]
        st["summary"] = f"{len(kept)} of {len(e.links)} facts kept"
    provs = [p for l in e.links if r.link(l) for p in l.provenance] + list(e.provenance)
    recorded = sorted(p.recorded_at for p in provs)
    ent = dump(e.model_copy(update={"links": sorted(kept, key=lambda l: (l.type, l.id))}))
    recent = []
    if include_encounters:
        recent = [ev for ev in events_mod.read_hot(c.kp) if (e.id in ev.participants or ev.context_id == e.id)
                  and (not r.limited or (r.source(ev.provenance.source_id) and all(
                      r.entity_id(x) for x in [*ev.participants, ev.context_id, ev.place_id] if x)))]
        recent = sorted(recent, key=lambda ev: timeutil.sort_key(ev.occurred_on), reverse=True)[:50]
    others = {i for l in kept for i in (l.from_id, l.to_id)} | {
        i for ev in recent for i in [*ev.participants, ev.context_id, ev.place_id] if i}
    names = {i: x.name for i, x in nodes.load_nodes(c.kp, sorted(others - {e.id})).items()}
    return NodeOut(entity=ent, redirected_from=id if e.id != id else None, names={e.id: e.name, **names},
                   encounter_summary=e.encounter_summary if include_encounters and not r.limited else [],
                   recent_events=recent,
                   provenance_summary=ProvenanceSummary(source_count=len({p.source_id for p in provs}) + sum(
                                                            x.provenance_dropped or 0 for x in [*e.links, e]),
                                                        first_recorded=recorded[0] if recorded else None,
                                                        last_recorded=recorded[-1] if recorded else None),
                   links_hidden=sum(1 for l in e.links if r.link(l)) - len(kept))


# ---------------------------------------------------------------- node_page
class NodePageOut(BaseModel):
    id: str
    name: str
    type: str
    markdown: str


def node_page(user_id: str, id: str) -> NodePageOut:
    """The entry as one readable page (Markdown), built from its record when asked for (D-051)."""
    c = ctx(user_id)
    try:
        e = nodes.load_node(c.kp, id)
    except nodes.NodeNotFound:
        raise not_found(f"entity {id}", "use find(name) to look up ids") from None
    if e.tombstone and not e.merged_into and e.free_attributes.get("_removed"):
        raise not_found(f"entity {id}", "it was removed")
    return NodePageOut(id=e.id, name=e.name, type=e.type, markdown=nodes.page(c.kp, e))


# ---------------------------------------------------------------- schema_get
class SchemaOut(BaseModel):
    schema_version: str
    entity_types: dict[str, dict]
    link_types: dict[str, dict]
    synonyms: dict[str, dict[str, str]]


def schema_get(user_id: str) -> SchemaOut:
    """Merged schema with every type tagged base | user (| pending from Phase 4)."""
    c = ctx(user_id)
    base = registry.load_base()
    merged = c.schema
    tag = lambda kind, name: "base" if name in getattr(base, kind) else "user"
    return SchemaOut(schema_version=merged.schema_version,
                     entity_types={n: {**d, "origin": tag("entity_types", n)} for n, d in merged.entity_types.items()},
                     link_types={n: {**d, "origin": tag("link_types", n)} for n, d in merged.link_types.items()},
                     synonyms=merged.synonyms)
