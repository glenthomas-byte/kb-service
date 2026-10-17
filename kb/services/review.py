"""Review services (plan 2.5): pending, get_proposal, confirm, reject, merge, reject_merge, split, schema_propose,
correct. Every change goes through the write paths (D-025)."""
import base64
import re
from typing import Any

from pydantic import BaseModel, Field

from kb import timeutil
from kb.content import sources as src_mod
from kb.content.store import ContentCommitSet, commit_content
from kb.extract.apply import ProposalEdits, apply_edits, apply_proposal
from kb.ids import uuid7
from kb.schema import registry
from kb.schema.models import (Entity, IdentityLink, Link, Proposal, ProposedEntity, Resolution, TestCase, dump)
from kb.services.context import UserCtx, ctx, embedder
from kb.services.errors import KbError, not_found
from kb.store import feed as feed_mod
from kb.store import files, git, nodes
from kb.store.commit import CommitSet, CommitValidationError, commit


# ---------------------------------------------------------------- records
def _proposal_path(c: UserCtx, pid: str):
    return c.kp.record_dir("proposals") / f"{pid}.json"


def load_proposal(c: UserCtx, pid: str) -> Proposal:
    p = _proposal_path(c, pid)
    if not p.exists():
        raise not_found(f"proposal {pid}", "call pending() to list open proposals")
    return files.read_json(p, Proposal)


def _all_proposals(c: UserCtx) -> list[Proposal]:
    d = c.kp.record_dir("proposals")
    return sorted((files.read_json(p, Proposal) for p in d.glob("*.json")), key=lambda p: (p.created_at, p.id)) \
        if d.exists() else []


def save_proposal(user_id: str, p: Proposal, by: str = "auto") -> None:
    """Record a new or updated proposal (one knowledge commit; feed entry proposal.created)."""
    _commit(ctx(user_id), CommitSet(user_id=user_id, reason=p.id, by=by, proposals_update=[p]))


def _identity_links(c: UserCtx) -> list[IdentityLink]:
    d = c.kp.record_dir("identity_links")
    return [files.read_json(p, IdentityLink) for p in d.glob("*.json")] if d.exists() else []


def _commit(c: UserCtx, cs: CommitSet):
    try:
        return commit(cs, embedder=embedder())
    except CommitValidationError as e:
        raise KbError("validation", str(e)) from None
    except files.LockTimeout:
        raise KbError("locked", "another change is being saved for this user", "retry in a moment") from None


def _node(c: UserCtx, eid: str, follow: bool = False) -> Entity:
    try:
        return nodes.load_node(c.kp, eid, follow_merges=follow)
    except nodes.NodeNotFound:
        raise not_found(f"entity {eid}", "use find(name) to look up ids") from None


# ---------------------------------------------------------------- pending / get_proposal
class PendingItem(BaseModel):
    id: str
    kind: str
    origin: str
    created_at: Any
    summary_line: str
    confidence: float
    flags: list[str]
    source_channel: str | None = None
    entity_count: int
    link_count: int


class PendingOut(BaseModel):
    proposals: list[PendingItem]
    next_cursor: str | None = None
    totals: dict[str, Any]


def _summary_line(p: Proposal) -> str:
    if p.kind == "schema":
        ch = p.schema_change or {}
        k = next(iter(ch), "change")
        return f"schema: {k} {(ch.get(k) or {}).get('name', '')}".strip()
    names = ", ".join(e.name for e in p.entities[:3]) + ("…" if len(p.entities) > 3 else "")
    return f"{p.kind}: {names or 'no entities'} · {len(p.links)} facts" + (
        f" · {len(p.invalidations)} changes" if p.invalidations else "")


def pending(user_id: str, kinds: list[str] | None = None, flags: list[str] | None = None,
            min_confidence: float | None = None, limit: int = 20, cursor: str | None = None) -> PendingOut:
    c = ctx(user_id)
    open_ = [p for p in _all_proposals(c) if p.status == "open"]
    by_flag: dict[str, int] = {}
    for p in open_:
        for f in p.flags:
            by_flag[f] = by_flag.get(f, 0) + 1
    rows = [p for p in open_ if (not kinds or p.kind in kinds) and (not flags or set(flags) & set(p.flags))
            and (min_confidence is None or p.confidence >= min_confidence)]
    start = int(base64.urlsafe_b64decode(cursor.encode()).decode()) if cursor else 0
    page = rows[start:start + limit]
    items = []
    for p in page:
        channel = None
        if p.source_ids:
            try:
                channel = src_mod.load(c.cp, p.source_ids[0]).channel
            except KeyError:
                pass
        items.append(PendingItem(id=p.id, kind=p.kind, origin=p.origin, created_at=p.created_at,
                                 summary_line=_summary_line(p), confidence=p.confidence, flags=p.flags,
                                 source_channel=channel, entity_count=len(p.entities), link_count=len(p.links)))
    nxt = start + limit
    return PendingOut(proposals=items,
                      next_cursor=base64.urlsafe_b64encode(str(nxt).encode()).decode() if nxt < len(rows) else None,
                      totals={"open": len(open_), "by_flag": dict(sorted(by_flag.items()))})


class SourceView(BaseModel):
    id: str
    channel: str
    received_at: Any
    tier: str
    text: str
    evidence_spans: list[dict] = Field(default_factory=list)   # {evidence, start, end}


class ProposalOut(BaseModel):
    proposal: dict
    sources: list[SourceView] = Field(default_factory=list)


def get_proposal(user_id: str, id: str) -> ProposalOut:
    c = ctx(user_id)
    p = load_proposal(c, id)
    evidence = [l.evidence for l in p.links if l.evidence]
    out = []
    for sid in p.source_ids:
        try:
            s = src_mod.load(c.cp, sid)
        except KeyError:
            continue
        spans = []
        for ev in evidence:
            i = s.text.find(ev)
            if i >= 0:
                spans.append({"evidence": ev, "start": i, "end": i + len(ev)})
        out.append(SourceView(id=s.id, channel=s.channel, received_at=s.received_at, tier=s.tier, text=s.text,
                              evidence_spans=spans))
    return ProposalOut(proposal=dump(p), sources=out)


# ---------------------------------------------------------------- confirm / reject
class ConfirmOut(BaseModel):
    proposal_id: str
    status: str
    git_sha: str | None = None
    created_entity_ids: list[str] = Field(default_factory=list)
    created_link_ids: list[str] = Field(default_factory=list)
    closed_link_ids: list[str] = Field(default_factory=list)
    retracted_link_ids: list[str] = Field(default_factory=list)
    feed_seq_range: tuple[int, int] | None = None
    warnings: list[str] = Field(default_factory=list)


def _archive_sources(c: UserCtx, source_ids: list[str], proposal_id: str | None, by: str) -> list[str]:
    """Record the proposal on its sources and move them to the archive (content area). Missing sources are skipped."""
    put, warnings = [], []
    for sid in source_ids:
        try:
            s = src_mod.load(c.cp, sid)
        except KeyError:
            warnings.append(f"source {sid} not found in content; left as is")
            continue
        ids = s.extraction_ids + ([proposal_id] if proposal_id and proposal_id not in s.extraction_ids else [])
        if s.tier == "archive":
            continue                                   # archive is append-only; extraction ids stay on the proposal
        put.append(s.model_copy(update={"extraction_ids": ids, "tier": "archive"}))
    if put:
        commit_content(ContentCommitSet(user_id=c.user_id, reason=proposal_id or "archive", by=by, sources_put=put),
                       embedder=embedder())
    return warnings


def _sha_for(c: UserCtx, pid: str) -> str | None:
    for entry in git.log(c.kp.root, 200):
        if entry["message"].endswith(pid):
            return entry["sha"]
    return None


def _bump(version: str) -> str:
    return str(int(version) + 1) if str(version).isdigit() else f"{version}.1"


def _apply_schema_change(ext: dict, change: dict) -> dict:
    ext = {"base_version": ext.get("base_version"), "version": ext.get("version", "0"),
           "entity_types": dict(ext.get("entity_types") or {}), "link_types": dict(ext.get("link_types") or {}),
           "synonyms": ext.get("synonyms") or {"entity_types": {}, "link_types": {}}}
    if "add_entity_type" in change:
        d = change["add_entity_type"]
        ext["entity_types"][d["name"]] = {"attributes": dict(d.get("attributes") or {})}
    elif "add_attribute" in change:
        d = change["add_attribute"]
        t = ext["entity_types"].setdefault(d["type"], {"attributes": {}})
        t.setdefault("attributes", {})[d["name"]] = d["attr_type"]
    elif "add_link_type" in change:
        d = change["add_link_type"]
        ext["link_types"][d["name"]] = {"from": list(d["from"]), "to": list(d["to"]),
                                        "attributes": dict(d.get("attributes") or {})}
    ext["version"] = _bump(ext["version"])
    return ext


def confirm(user_id: str, proposal_id: str, edits: ProposalEdits | None = None, by: str = "user") -> ConfirmOut:
    if "awaiting_dedupe" in load_proposal(ctx(user_id), proposal_id).flags:
        raise KbError("conflict", "this proposal waits for its duplicate check",
                      "do the dedupe task (next_tasks kinds=['dedupe']) first")
    c = ctx(user_id)
    p = load_proposal(c, proposal_id)
    if p.status == "confirmed":
        return ConfirmOut(**{**(p.outcome or {}), "proposal_id": p.id, "status": "confirmed",
                             "git_sha": _sha_for(c, p.id)})
    if p.status != "open":
        raise KbError("conflict", f"proposal {p.id} is {p.status}", "only open proposals can be confirmed")
    now = timeutil.now_utc()
    if p.kind == "schema":
        try:
            new_ext = _apply_schema_change(registry.load_user(c.kp.root).to_dict(), p.schema_change or {})
            registry.merge(registry.load_base(), registry.Schema.from_dict(new_ext))
        except (registry.SchemaError, KeyError) as e:
            raise KbError("validation", f"schema change cannot be applied: {e}") from None
        done = p.model_copy(update={"status": "confirmed", "decided_at": now, "decided_by": by, "outcome": {}})
        r = _commit(c, CommitSet(user_id=user_id, reason=p.id, by=by, schema_update=new_ext, proposals_update=[done]))
        return ConfirmOut(proposal_id=p.id, status="confirmed", git_sha=r.sha, feed_seq_range=r.feed_seq_range)
    if p.kind not in ("extraction", "correction", "import"):
        raise KbError("conflict", f"{p.kind} proposals are applied by their own tool", "use merge() or split()")
    p2 = apply_edits(p, edits)
    a = apply_proposal(user_id, c.kp, p2, c.schema, by=by)
    outcome = {"created_entity_ids": a.created_entity_ids, "created_link_ids": a.created_link_ids,
               "closed_link_ids": a.closed_link_ids, "retracted_link_ids": a.retracted_link_ids}
    done = p.model_copy(update={"status": "confirmed", "decided_at": now, "decided_by": by, "flags": a.flags,
                                "edits": edits.model_dump(exclude_defaults=True) if edits else None, "outcome": outcome})
    a.cs.proposals_update = [done]
    r = _commit(c, a.cs)
    warnings = list(r.warnings) + _archive_sources(c, p.source_ids, p.id, by)
    return ConfirmOut(proposal_id=p.id, status="confirmed", git_sha=r.sha, feed_seq_range=r.feed_seq_range,
                      warnings=warnings, **outcome)


class RejectOut(BaseModel):
    proposal_id: str
    status: str
    test_case_id: str | None = None
    archived_source_ids: list[str] = Field(default_factory=list)


def reject(user_id: str, proposal_id: str, reason: str | None = None, save_test_case: bool = True,
           by: str = "user") -> RejectOut:
    c = ctx(user_id)
    p = load_proposal(c, proposal_id)
    if p.status == "rejected":
        return RejectOut(proposal_id=p.id, status="rejected")
    if p.status != "open":
        raise KbError("conflict", f"proposal {p.id} is {p.status}", "only open proposals can be rejected")
    now = timeutil.now_utc()
    done = p.model_copy(update={"status": "rejected", "decided_at": now, "decided_by": by,
                                "edits": {"reason": reason} if reason else None})
    tc = None
    if save_test_case and p.kind in ("extraction", "correction"):
        tc = TestCase(id=uuid7(), kind="correction" if p.kind == "correction" else "extraction",
                      source_ids=p.source_ids, expected={"rejected": True, "reason": reason, "proposal": dump(p)},
                      created_from=p.id, schema_version=c.schema.schema_version,
                      prompt_version=p.prompt_version or "none", created_at=now)
    _commit(c, CommitSet(user_id=user_id, reason=p.id, by=by, proposals_update=[done], tests_upsert=[tc] if tc else []))
    still_open = {sid for q in _all_proposals(c) if q.status == "open" for sid in q.source_ids}
    to_archive = [sid for sid in p.source_ids if sid not in still_open]
    _archive_sources(c, to_archive, None, by)
    return RejectOut(proposal_id=p.id, status="rejected", test_case_id=tc.id if tc else None,
                     archived_source_ids=to_archive)


# ---------------------------------------------------------------- merge / reject_merge / split
def _repoint(l: Link, old: str, new: Entity) -> Link:
    upd = {}
    if l.from_id == old:
        upd.update(from_id=new.id, from_type=new.type)
    if l.to_id == old:
        upd.update(to_id=new.id, to_type=new.type)
    return l.model_copy(update=upd)


def _same_fact(a: Link, b: Link) -> bool:
    keys = ("from_id", "type", "to_id", "attributes", "valid_from", "valid_to", "status")
    return all(getattr(a, k) == getattr(b, k) for k in keys)


class MergeOut(BaseModel):
    proposal_id: str
    kept_id: str
    dropped_id: str
    moved_link_count: int
    deduplicated_link_count: int
    removed_self_link_count: int


def merge(user_id: str, keep_id: str, drop_id: str, reason: str | None = None, by: str = "user") -> MergeOut:
    c = ctx(user_id)
    if keep_id == drop_id:
        raise KbError("validation", "keep_id and drop_id are the same")
    keep, drop = _node(c, keep_id), _node(c, drop_id)
    for e in (keep, drop):
        if e.tombstone:
            raise KbError("conflict", f"entity {e.id} is already merged or deleted",
                          f"it points to {e.merged_into}" if e.merged_into else None)
    if keep.type != drop.type:
        raise KbError("conflict", f"cannot merge a {drop.type} into a {keep.type}", "change the type first (Phase 9)")
    now = timeutil.now_utc()
    pid = uuid7()
    detach, upsert = [], []
    moved = dedup = selfl = 0
    keep_links = list(keep.links)
    for l in drop.links:
        other = l.to_id if l.from_id == drop.id else l.from_id
        detach.append((drop.id, l.id))
        if other == keep.id:                                    # would become a self-link
            detach.append((keep.id, l.id))
            selfl += 1
            continue
        moved_l = _repoint(l, drop.id, keep)
        twin = next((k for k in keep_links if _same_fact(k, moved_l)), None)
        if twin:                                                # identical fact already on keep: fold provenance in
            detach.append((other, l.id))
            twin = twin.model_copy(update={"provenance": [*twin.provenance, *l.provenance]})
            keep_links = [twin if k.id == twin.id else k for k in keep_links]
            upsert.append(twin)
            dedup += 1
        else:
            upsert.append(moved_l)
            moved += 1
    aliases = list(keep.aliases)
    for a in [drop.name, *drop.aliases]:
        if a.casefold() != keep.name.casefold() and a.casefold() not in {x.casefold() for x in aliases}:
            aliases.append(a)
    attrs, free = dict(keep.attributes), dict(keep.free_attributes)
    for k, v in drop.attributes.items():
        if k not in attrs:
            attrs[k] = v
        elif attrs[k] != v:
            free.setdefault("_merge_conflicts", {})[k] = [attrs[k], v]
    new_keep = keep.model_copy(update={"aliases": aliases, "attributes": attrs, "free_attributes": free,
                                       "encounter_summary": [*keep.encounter_summary, *drop.encounter_summary],
                                       "provenance": [*keep.provenance, *drop.provenance], "updated_at": now})
    new_drop = drop.model_copy(update={"tombstone": True, "merged_into": keep.id, "updated_at": now})
    existing = [x for x in _identity_links(c) if {x.a_id, x.b_id} == {keep.id, drop.id} and x.relation == "same_as"]
    ident = [x.model_copy(update={"status": "confirmed", "decided_at": now}) for x in existing] or [
        IdentityLink(id=uuid7(), a_id=keep.id, b_id=drop.id, relation="same_as", confidence=1.0, status="confirmed",
                     reason=reason or "merged by owner", created_at=now, decided_at=now)]
    prop = Proposal(id=pid, kind="merge", origin="user", source_ids=[], status="confirmed", created_at=now,
                    decided_at=now, decided_by=by, edits={"keep_id": keep.id, "drop_id": drop.id, "reason": reason},
                    outcome={"moved_link_count": moved, "deduplicated_link_count": dedup,
                             "removed_self_link_count": selfl})
    _commit(c, CommitSet(user_id=user_id, reason=pid, by=by, entities_upsert=[new_keep, new_drop],
                         links_detach=detach, links_upsert=upsert, identity_links_upsert=ident, proposals_update=[prop]))
    return MergeOut(proposal_id=pid, kept_id=keep.id, dropped_id=drop.id, moved_link_count=moved,
                    deduplicated_link_count=dedup, removed_self_link_count=selfl)


class RejectMergeOut(BaseModel):
    identity_link_id: str
    superseded_proposal_ids: list[str] = Field(default_factory=list)


def reject_merge(user_id: str, a_id: str, b_id: str, reason: str, by: str = "user") -> RejectMergeOut:
    c = ctx(user_id)
    a, b = _node(c, a_id), _node(c, b_id)
    now = timeutil.now_utc()
    links = [x.model_copy(update={"status": "rejected", "decided_at": now}) for x in _identity_links(c)
             if {x.a_id, x.b_id} == {a.id, b.id} and x.relation == "same_as" and x.status == "suspected"]
    nl = IdentityLink(id=uuid7(), a_id=a.id, b_id=b.id, relation="not_same_as", confidence=1.0, status="confirmed",
                      reason=reason, created_at=now, decided_at=now)
    superseded = []
    for p in _all_proposals(c):
        if p.status != "open":
            continue
        for pe in p.entities:
            cands = {pe.resolution.matched_id, *(i for i, _ in pe.resolution.candidates)}
            if pe.resolution.decision == "merge_candidate" and {a.id, b.id} & cands:
                superseded.append(p.model_copy(update={"status": "superseded", "decided_at": now, "decided_by": by,
                                                       "edits": {"note": f"{a.name} and {b.name} are different; "
                                                                         f"re-resolve {pe.ref} as new"}}))
                break
    _commit(c, CommitSet(user_id=user_id, reason=nl.id, by=by, identity_links_upsert=[nl, *links],
                         proposals_update=superseded))
    return RejectMergeOut(identity_link_id=nl.id, superseded_proposal_ids=[p.id for p in superseded])


class SplitOut(BaseModel):
    proposal_id: str
    original_id: str
    new_id: str
    moved_link_count: int


def split(user_id: str, node_id: str, new_name: str, move_link_ids: list[str], move_aliases: list[str] | None = None,
          reason: str | None = None, by: str = "user") -> SplitOut:
    c = ctx(user_id)
    orig = _node(c, node_id)
    if orig.tombstone:
        raise KbError("conflict", f"entity {orig.id} is merged or deleted")
    have = {l.id: l for l in orig.links}
    missing = [i for i in move_link_ids if i not in have]
    if missing:
        raise KbError("validation", f"links not on {orig.name}: {', '.join(missing)}", "use get_node to see its links")
    bad_alias = [a for a in (move_aliases or []) if a not in orig.aliases]
    if bad_alias:
        raise KbError("validation", f"aliases not on {orig.name}: {', '.join(bad_alias)}")
    now = timeutil.now_utc()
    pid = uuid7()
    new = Entity(id=uuid7(), type=orig.type, name=new_name, aliases=list(move_aliases or []),
                 schema_version=c.schema.schema_version, created_at=now, updated_at=now)
    upsert, detach = [], []
    for lid in move_link_ids:
        detach.append((orig.id, lid))
        upsert.append(_repoint(have[lid], orig.id, new))
    orig2 = orig.model_copy(update={"aliases": [a for a in orig.aliases if a not in (move_aliases or [])],
                                    "updated_at": now})
    ident = IdentityLink(id=uuid7(), a_id=orig.id, b_id=new.id, relation="not_same_as", confidence=1.0,
                         status="confirmed", reason=reason or "split by owner", created_at=now, decided_at=now)
    prop = Proposal(id=pid, kind="split", origin="user", source_ids=[], status="confirmed", created_at=now,
                    decided_at=now, decided_by=by, edits={"node_id": orig.id, "new_id": new.id, "reason": reason},
                    outcome={"moved_link_ids": move_link_ids})
    _commit(c, CommitSet(user_id=user_id, reason=pid, by=by, entities_upsert=[orig2, new], links_detach=detach,
                         links_upsert=upsert, identity_links_upsert=[ident], proposals_update=[prop],
                         feed_extra=[feed_mod.entry(feed_mod.FeedOp.entity_split, by, now, pid,
                                                    entity=orig.id, into=new.id)]))
    return SplitOut(proposal_id=pid, original_id=orig.id, new_id=new.id, moved_link_count=len(move_link_ids))


# ---------------------------------------------------------------- schema_propose / correct
class SchemaProposeOut(BaseModel):
    proposal_id: str
    preview: str
    joined_existing: bool = False


def schema_propose(user_id: str, change: dict, reason: str | None = None, by: str = "user") -> SchemaProposeOut:
    c = ctx(user_id)
    kinds = [k for k in ("add_entity_type", "add_attribute", "add_link_type", "rename") if k in change]
    if len(kinds) != 1:
        raise KbError("validation", "change must contain exactly one of add_entity_type, add_attribute, "
                                    "add_link_type, rename")
    if kinds[0] == "rename":
        raise KbError("not_ready", "renames need migrations (Phase 9)")
    try:
        candidate = _apply_schema_change(registry.load_user(c.kp.root).to_dict(), change)
        registry.merge(registry.load_base(), registry.Schema.from_dict(candidate))
    except (registry.SchemaError, KeyError, TypeError) as e:
        raise KbError("validation", f"invalid schema change: {e}") from None
    name = (change[kinds[0]] or {}).get("name") if kinds[0] != "add_attribute" else None
    if kinds[0] == "add_entity_type" and name in c.schema.entity_types:
        raise KbError("conflict", f"type {name!r} already exists")
    preview = f"+ {kinds[0]}: {change[kinds[0]]}"
    for p in _all_proposals(c):                  # D-015: suggestions of the same new type collect into one approval
        if p.status == "open" and p.kind == "schema" and p.schema_change == change:
            return SchemaProposeOut(proposal_id=p.id, preview=preview, joined_existing=True)
    now = timeutil.now_utc()
    flag = "new_entity_type" if kinds[0] == "add_entity_type" else "schema_change"
    prop = Proposal(id=uuid7(), kind="schema", origin="user", source_ids=[], flags=[flag], created_at=now,
                    schema_change=change, edits={"reason": reason} if reason else None)
    _commit(c, CommitSet(user_id=user_id, reason=prop.id, by=by, proposals_update=[prop]))
    return SchemaProposeOut(proposal_id=prop.id, preview=preview)


class CorrectOut(BaseModel):
    proposal_id: str | None = None
    status: str


_ATTR_EDIT = re.compile(r"^\s*([A-Za-z_][\w]*)\s*=\s*(.+?)\s*$")


def correct(user_id: str, text: str, answer_id: str | None = None, node_id: str | None = None,
            by: str = "user") -> CorrectOut:
    c = ctx(user_id)
    if not answer_id and not node_id:
        raise KbError("validation", "give answer_id or node_id")
    m = _ATTR_EDIT.match(text)
    if not (node_id and m):
        raise KbError("not_ready", "only `<attribute>=<value>` corrections on a node are supported until Phase 6",
                      "e.g. correct(node_id, 'job=nurse')")
    e = _node(c, node_id, follow=True)
    now = timeutil.now_utc()
    pid = uuid7()
    pe = ProposedEntity(ref="e1", type=e.type, name=e.name, attributes={m.group(1): m.group(2)},
                        resolution=Resolution(decision="match", matched_id=e.id))
    prop = Proposal(id=pid, kind="correction", origin="user", source_ids=[pid], entities=[pe], created_at=now,
                    edits={"text": text, "answer_id": answer_id})
    _commit(c, CommitSet(user_id=user_id, reason=pid, by=by, proposals_update=[prop]))
    return CorrectOut(proposal_id=pid, status="open")
