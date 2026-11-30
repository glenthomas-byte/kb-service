"""Everything the web's entry view needs in one request (Home+ cards): the entry, a brief card for every entry it
is linked to, the messages it came from grouped by place (Slack channel, email…), the questions whose answers used
it, and what about it waits for the owner. Built from the stored data, no AI; web only (AI apps have get_node)."""
from typing import Any

from pydantic import BaseModel, Field

from kb.content import mentions as mentions_mod
from kb.content import store as content_store
from kb.schema.models import Answer, dump
from kb.services.context import ctx
from kb.services.errors import KbError, not_found
from kb.store import files, nodes

# The details a linked entry's card shows first, by type.
KEY = {"person": ["job", "title", "role", "email"], "table": ["grain", "schema", "database"],
       "column": ["data_type", "description"], "metric": ["definition", "unit"],
       "business_rule": ["statement"], "process": ["schedule", "owner"], "step": ["order"],
       "document": ["doc_type", "uri"], "organization": ["industry", "website"], "group": ["schedule"],
       "place": ["city", "country"], "event": ["date", "location"]}
MESSAGES_MAX = 60
CARD_DETAILS = 2


class Brief(BaseModel):
    """A linked entry, as its card shows it."""
    id: str
    name: str
    type: str
    summary: str = ""
    details: dict[str, str] = Field(default_factory=dict)
    sources: int = 0
    gone: bool = False                           # merged away or removed


class MessageBrief(BaseModel):
    id: str
    channel: str
    place: str | None = None                     # Slack channel name, when there is one
    received_at: Any = None
    snippet: str = ""


class AskedBrief(BaseModel):
    id: str
    question: str
    created_at: Any = None


class AttentionBrief(BaseModel):
    id: str
    kind: str
    summary_line: str
    flags: list[str] = Field(default_factory=list)


class EntryViewOut(BaseModel):
    entity: dict
    names: dict[str, str] = Field(default_factory=dict)
    neighbours: dict[str, Brief] = Field(default_factory=dict)
    source_count: int = 0
    last_recorded: Any = None
    messages: list[MessageBrief] = Field(default_factory=list)
    messages_total: int = 0
    asked: list[AskedBrief] = Field(default_factory=list)
    attention: list[AttentionBrief] = Field(default_factory=list)


def _brief(e) -> Brief:
    details = {**e.free_attributes, **e.attributes}
    keys = [k for k in KEY.get(e.type, []) if details.get(k) not in (None, "")]
    provs = {p.source_id for l in e.links for p in l.provenance} | {p.source_id for p in e.provenance}
    return Brief(id=e.id, name=e.name, type=e.type, summary=e.summary or "",
                 details={k: str(details[k])[:200] for k in keys[:CARD_DETAILS]}, sources=len(provs),
                 gone=bool(e.tombstone))


def entry_view(user_id: str, id: str) -> EntryViewOut:
    c = ctx(user_id)
    try:
        e = nodes.load_node(c.kp, id)
    except nodes.NodeNotFound:
        raise not_found(f"entity {id}", "use find(name) to look up ids") from None
    if e.tombstone and not e.merged_into and e.free_attributes.get("_removed"):
        raise KbError("not_found", f"{e.name} was removed")

    others = sorted({i for l in e.links for i in (l.from_id, l.to_id)} - {e.id})
    loaded = nodes.load_nodes(c.kp, others)
    neighbours = {i: _brief(x) for i, x in loaded.items()}
    provs = [p for l in e.links for p in l.provenance] + list(e.provenance)
    recorded = sorted(p.recorded_at for p in provs)

    # the messages it came from: the mentions index, then each message's first passage from the word index
    from kb.services.messages import _browse_snippet, _place
    rows = mentions_mod.sources(c.cp, e.id, limit=MESSAGES_MAX)
    ids = [r["source_id"] for r in rows]
    msgs: dict[str, MessageBrief] = {}
    if ids:
        for h in content_store.text_index(c.cp).search(None, source_ids=ids, limit=MESSAGES_MAX * 20):
            m = msgs.get(h.source_id)
            if m is None:
                m = msgs[h.source_id] = MessageBrief(id=h.source_id, channel=h.channel, received_at=h.received_at,
                                                     snippet=_browse_snippet(h.text))
            if h.chunk_id.endswith(":0"):
                m.snippet, m.place = _browse_snippet(h.text), _place(h.channel, h.text) or m.place
            elif m.place is None:
                m.place = _place(h.channel, h.text)
    ordered = [msgs[i] for i in ids if i in msgs]

    # questions whose answers used it, newest first
    link_ids = {l.id for l in e.links}
    asked = []
    for p in c.kp.record_files("answers"):
        a = files.read_json(p, Answer)
        if e.id in a.node_ids or e.id in a.cited or link_ids & (set(a.link_ids) | set(a.cited)):
            asked.append(AskedBrief(id=a.id, question=a.question, created_at=a.created_at))
    asked.sort(key=lambda a: str(a.created_at), reverse=True)

    # what about it waits for the owner (possible duplicates, unconfirmed claims, other decisions)
    from kb.services.review import _open_proposals, _summary_line
    attention = []
    for p in _open_proposals(c):
        text = p.model_dump_json()
        if e.id in text or any(i in text for i in link_ids):
            attention.append(AttentionBrief(id=p.id, kind=p.kind, summary_line=_summary_line(p, c), flags=p.flags))

    return EntryViewOut(entity=dump(e), names={e.id: e.name, **{i: x.name for i, x in loaded.items()}},
                        neighbours=neighbours, source_count=len({p.source_id for p in provs}),
                        last_recorded=recorded[-1] if recorded else None, messages=ordered,
                        messages_total=len(mentions_mod.sources(c.cp, e.id)), asked=asked[:20],
                        attention=attention[:20])
