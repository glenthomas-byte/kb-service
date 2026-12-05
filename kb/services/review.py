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
from kb.schema.models import (Entity, IdentityLink, Link, Proposal, ProposedEntity, Provenance, Resolution, Status,
                              TestCase, dump)
from kb.store import links as links_mod
from kb.services.context import UserCtx, ctx, embedder
from kb.services.errors import KbError, not_found
from kb.store import feed as feed_mod
from kb.store import files, git, nodes
from kb.store.commit import CommitSet, CommitValidationError, commit


# ---------------------------------------------------------------- records
def _proposal_path(c: UserCtx, pid: str):
    return c.kp.find_record("proposals", pid)


def load_proposal(c: UserCtx, pid: str) -> Proposal:
    p = _proposal_path(c, pid)
    if not p.exists():
        raise not_found(f"proposal {pid}", "call pending() to list open proposals")
    return files.read_json(p, Proposal)


def _all_proposals(c: UserCtx) -> list[Proposal]:
    return sorted((files.read_json(p, Proposal) for p in c.kp.record_files("proposals")),
                  key=lambda p: (p.created_at, p.id))


def _open_proposals(c: UserCtx) -> list[Proposal]:
    """Only the open ones, through the open-proposals index (Phase 13): proposals grow by one per message."""
    from kb.store import open_proposals
    out = [files.read_json(p, Proposal) for i in open_proposals.read(c.kp)
           if (p := c.kp.find_record("proposals", i)).exists()]
    return sorted((p for p in out if p.status == "open"), key=lambda p: (p.created_at, p.id))


def _dropped(*xs) -> int | None:
    """Trimmed-source counts added up when two facts or entries become one (D-039 item 1)."""
    return sum(x.provenance_dropped or 0 for x in xs) or None


def save_proposal(user_id: str, p: Proposal, by: str = "auto") -> None:
    """Record a new or updated proposal (one knowledge commit)."""
    save_proposals(user_id, [p], by)


def save_proposals(user_id: str, ps: list[Proposal], by: str = "auto") -> None:
    if ps:
        _commit(ctx(user_id), CommitSet(user_id=user_id, reason=ps[0].id, by=by, proposals_update=ps))


def _open_targets(c: UserCtx, kind: str, match) -> list[Proposal]:
    return [q for q in _open_proposals(c) if q.kind == kind and match(q.target or {})]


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


def _summary_line(p: Proposal, c: UserCtx | None = None) -> str:
    t = p.target or {}
    if p.kind == "merge" and t:
        return f"possible duplicate: {_name(c, t.get('drop_id'))} may be {_name(c, t.get('keep_id'))}"
    if p.kind == "claim" and t.get("attribute"):
        return f"claim: {_name(c, t.get('node_id'))} {t['attribute']} = {t.get('value')!r} (unconfirmed)"
    if p.kind == "claim":
        return f"claim: {_fact_line(c, t.get('node_id'), t.get('link_id'))} (unconfirmed)"
    if p.kind == "never_store":
        from kb import contexts as cx_mod
        from kb.services import never_store
        return never_store.suggestion_line(cx_mod.load(c.kp) if c is not None else None, t)
    if p.kind == "schema":
        ch = p.schema_change or {}
        k = next(iter(ch), "change")
        return f"schema: {k} {(ch.get(k) or {}).get('name', '')}".strip()
    if p.invalidations and {"retraction", "overrides_owner_fact"} & set(p.flags):
        from kb.extract.apply import _find_link_owner
        inv = p.invalidations[0]
        owner = _find_link_owner(c.kp, inv.link_id, []) if c is not None else None
        fact = _fact_line(c, owner.id, inv.link_id) if owner else f"fact {inv.link_id}"
        what = "never true" if "retraction" in p.flags else f"ends your own fact ({inv.action})"
        return f"{what}: {fact}" + (f" — “{inv.reason[:120]}”" if inv.reason else "")
    if "waits_for_new_type" in p.flags and p.links:
        return f"waits for a new type: {len(p.links)} fact(s) — “{(p.links[0].evidence or '')[:120]}”"
    names = ", ".join(e.name for e in p.entities[:3]) + ("…" if len(p.entities) > 3 else "")
    return f"{p.kind}: {names or 'no entities'} · {len(p.links)} facts" + (
        f" · {len(p.invalidations)} changes" if p.invalidations else "")


def _fact_line(c: UserCtx | None, node_id: str | None, link_id: str | None) -> str:
    """'Dev Patel related_to Maya (relation: daughter)' for a stored fact."""
    if c is not None and node_id and link_id:
        try:
            l = next((x for x in nodes.load_node(c.kp, node_id).links if x.id == link_id), None)
        except nodes.NodeNotFound:
            l = None
        if l is not None:
            attrs = ", ".join(f"{k}: {v}" for k, v in l.attributes.items())
            return f"{_name(c, l.from_id)} {l.type} {_name(c, l.to_id)}" + (f" ({attrs})" if attrs else "")
    return f"fact {link_id}"


def _name(c: UserCtx | None, eid: str | None) -> str:
    if not eid:
        return "?"
    if c is not None:
        try:
            return nodes.load_node(c.kp, eid).name
        except nodes.NodeNotFound:
            pass
    return eid[-6:]


def _item(p: Proposal, c: UserCtx, channel: str | None) -> PendingItem:
    return PendingItem(id=p.id, kind=p.kind, origin=p.origin, created_at=p.created_at, summary_line=_summary_line(p, c),
                       confidence=p.confidence, flags=p.flags, source_channel=channel, entity_count=len(p.entities),
                       link_count=len(p.links))


def _in_view(c: UserCtx, shown, p: Proposal) -> bool:
    """A review item's context: of the message it came from, else of the entry it is about (D-055 views)."""
    if isinstance(shown, _KeyView):
        return shown.r.proposal(p)
    from kb import contexts as cx_mod
    cx = cx_mod.load(c.kp)
    if p.kind == "never_store":                       # D-059: the level it is for (everywhere: every view)
        lv = (p.target or {}).get("level")
        return True if lv == "everywhere" else shown(lv)
    if p.source_ids:
        try:
            s_ = src_mod.load(c.cp, p.source_ids[0])
            return shown(cx.of_message(s_.account, s_.context))
        except KeyError:
            pass
    for i in [*(p.target or {}).values(), *[e.resolution.matched_id for e in p.entities if e.resolution]]:
        if isinstance(i, str):
            try:
                return shown(nodes.load_node(c.kp, i).context)
            except Exception:
                continue
    return shown(None)


def _view(c: UserCtx, context: str | None):
    from kb import contexts as cx_mod
    if context is None and cx_mod.reach(cx_mod.load(c.kp)) is not None:
        return _key_view(c)                          # an app limited to some contexts (D-057 step 4)
    if context is None:
        return None
    try:
        return cx_mod.view(c.kp, context)
    except ValueError as e:
        raise KbError("validation", str(e), "ids are in contexts") from None


class _KeyView:
    """The review items an app limited to some contexts may see: _in_view asks `shown` about a context id; this
    answers about whole items through key_reach instead."""

    def __init__(self, c: UserCtx):
        from kb.services import key_reach
        self.r = key_reach.reach(c)


def _key_view(c: UserCtx) -> "_KeyView":
    return _KeyView(c)


def pending(user_id: str, kinds: list[str] | None = None, flags: list[str] | None = None,
            min_confidence: float | None = None, limit: int = 20, cursor: str | None = None,
            context: str | None = None) -> PendingOut:
    """Items that need the owner's decision. Unconfirmed claims are listed separately (`unconfirmed`) unless asked
    for with kinds=["claim"] (D-030 item 10)."""
    c = ctx(user_id)
    every = _open_proposals(c)
    if (shown := _view(c, context)) is not None:
        every = [p for p in every if _in_view(c, shown, p)]
    claims = sum(1 for p in every if p.kind == "claim")
    open_ = every if kinds and "claim" in kinds else [p for p in every if p.kind != "claim"]
    open_.sort(key=lambda p: "reminder" not in p.flags)               # reminders first (D-034 item 2)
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
        items.append(_item(p, c, channel))
    nxt = start + limit
    return PendingOut(proposals=items,
                      next_cursor=base64.urlsafe_b64encode(str(nxt).encode()).decode() if nxt < len(rows) else None,
                      totals={"open": len(open_), "by_flag": dict(sorted(by_flag.items())),
                              "unconfirmed_claims": claims})


def unconfirmed(user_id: str, limit: int = 20, cursor: str | None = None) -> PendingOut:
    """Unconfirmed claims: stored and used with a warning; confirmed by the owner (confirm) or by a later message."""
    return pending(user_id, kinds=["claim"], limit=limit, cursor=cursor)


class ClaimGroup(BaseModel):
    key: str                                   # the thread (channel:context_ref) or the message id
    title: str                                 # the first line of the first message
    preview: str = ""                          # what follows it, shortened
    channel: str | None = None
    received_at: Any = None
    source_ids: list[str]
    claims: list[PendingItem]


class ClaimGroupsOut(BaseModel):
    groups: list[ClaimGroup]
    total: int


def claim_groups(user_id: str, context: str | None = None) -> ClaimGroupsOut:
    """Unconfirmed claims grouped by the thread or message they came from, newest first (D-036 item 4): the owner
    can confirm or reject a whole group with `decide_claims`."""
    c = ctx(user_id)
    groups: dict[str, ClaimGroup] = {}
    shown = _view(c, context)
    claims = [p for p in _open_proposals(c) if p.kind == "claim" and (shown is None or _in_view(c, shown, p))]
    for p in sorted(claims, key=lambda p: p.created_at):
        s = None
        if p.source_ids:
            try:
                s = src_mod.load(c.cp, p.source_ids[0])
            except KeyError:
                pass
        key = f"{s.channel}:{s.context_ref}" if s and s.context_ref else (s.id if s else f"proposal:{p.id}")
        g = groups.get(key)
        if g is None:
            lines = [x.strip() for x in (s.text if s else _summary_line(p, c)).split("\n") if x.strip()]
            head = re.match(r"^\[(#[^\]]+)\] thread started", lines[0]) if lines else None
            if head:                    # a Slack thread: "#channel · what was asked", not the header line
                lines = [x for x in lines[1:] if not x.startswith("source:")]
            title, body = (lines[0] if lines else ""), " ".join(" ".join(lines[1:]).split())
            g = groups[key] = ClaimGroup(key=key, title=(f"{head.group(1)} · " if head else "") + _short(title, 100),
                                         preview=_short(body, 220),
                                         channel=s.channel if s else None, received_at=s.received_at if s else None,
                                         source_ids=[], claims=[])
        g.source_ids = list(dict.fromkeys([*g.source_ids, *p.source_ids]))
        g.claims.append(_item(p, c, s.channel if s else None))
    out = sorted(groups.values(), key=lambda g: str(g.received_at or ""), reverse=True)
    return ClaimGroupsOut(groups=out, total=len(claims))


def _short(text: str, n: int) -> str:
    return text[:n] + ("…" if len(text) > n else "")


class DecideClaimsOut(BaseModel):
    confirmed: list[str] = Field(default_factory=list)
    rejected: list[str] = Field(default_factory=list)
    skipped: list[dict] = Field(default_factory=list)          # {id, why}


def decide_claims(user_id: str, ids: list[str], accept: bool, reason: str | None = None,
                  by: str = "user") -> DecideClaimsOut:
    """Confirm or reject several claims at once — a group from `claim_groups`. Ids that are not open claims are
    skipped with the reason; the others are decided one by one, as with confirm / reject."""
    c = ctx(user_id)
    out = DecideClaimsOut()
    for i in dict.fromkeys(ids):
        try:
            p = load_proposal(c, i)
        except KbError as e:
            out.skipped.append({"id": i, "why": e.message})
            continue
        if p.kind != "claim" or p.status != "open":
            out.skipped.append({"id": i, "why": f"not an open claim ({p.kind}, {p.status})"})
            continue
        if accept:
            confirm(user_id, i, by=by)
            out.confirmed.append(i)
        else:
            reject(user_id, i, reason, by=by)
            out.rejected.append(i)
    return out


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
    evidence = [l.evidence for l in p.links if l.evidence] + [i.reason for i in p.invalidations if i.reason]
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
    ref_ids: dict[str, str] = Field(default_factory=dict)
    added_attributes: dict[str, list[str]] = Field(default_factory=dict)
    attribute_claims: list[dict] = Field(default_factory=list)
    claim_link_ids: list[str] = Field(default_factory=list)
    confirmed_claims: list[dict] = Field(default_factory=list)
    reinforced_link_ids: list[str] = Field(default_factory=list)
    replaced_attributes: list[dict] = Field(default_factory=list)
    redated: list[dict] = Field(default_factory=list)
    created_events: list[dict] = Field(default_factory=list)
    events_updated: list[dict] = Field(default_factory=list)
    created_series: list[dict] = Field(default_factory=list)
    ended_series: list[dict] = Field(default_factory=list)
    alias_collisions: list[dict] = Field(default_factory=list)


def _archive_sources(c: UserCtx, source_ids: list[str], proposal_id: str | None, by: str,
                     quotes: list[tuple[str, list[str]]] | None = None, used: list[str] | None = None) -> list[str]:
    """Record the proposal on its sources and move them to the archive (content area). Missing sources are skipped.
    Phase 4.7: passages are tagged with the entities whose evidence they contain (`quotes`: evidence → entity ids),
    and the entities the extraction used are added to the source's mentions (how=extracted)."""
    from kb.content import chunks as chunks_mod
    from kb.extract.checks import is_quote
    from kb.schema.models import SourceMention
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
        upd = {"extraction_ids": ids, "tier": "archive"}
        if quotes:
            cs_ = chunks_mod.chunks_for(s)
            upd["chunks"] = [ch.model_copy(update={"node_ids": sorted({i for q, ent in quotes if is_quote(q, ch.text)
                                                                       for i in ent})}) for ch in cs_]
        if used:
            have = {m.entity_id for m in s.mentions}
            upd["mentions"] = [*s.mentions, *(SourceMention(entity_id=i, how="extracted")
                                              for i in dict.fromkeys(used) if i not in have)]
        put.append(s.model_copy(update=upd))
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
           "synonyms": {k: dict(v) for k, v in (ext.get("synonyms") or {}).items()},
           "event_kinds": dict(ext.get("event_kinds") or {}),
           "link_endpoints": {k: {s: list(v.get(s) or []) for s in ("from", "to")}
                              for k, v in (ext.get("link_endpoints") or {}).items()}}
    if "add_entity_type" in change:
        d = change["add_entity_type"]
        ext["entity_types"][d["name"]] = {"description": str(d.get("description") or ""),
                                          "attributes": dict(d.get("attributes") or {})}
    elif "add_attribute" in change:
        d = change["add_attribute"]
        t = ext["entity_types"].setdefault(d["type"], {"attributes": {}})
        t.setdefault("attributes", {})[d["name"]] = d["attr_type"]
    elif "add_event_kind" in change:
        d = change["add_event_kind"]
        ext.setdefault("event_kinds", {})[d["name"]] = {"description": d.get("description", "")}
    elif "add_link_type" in change:
        d = change["add_link_type"]
        ext["link_types"][d["name"]] = {"from": list(d["from"]), "to": list(d["to"]),
                                        "attributes": dict(d.get("attributes") or {})}
    elif "add_link_endpoint" in change:                  # widening (Phase 10, D-034 item 4)
        d = change["add_link_endpoint"]
        sides = ext["link_endpoints"].setdefault(d["link_type"], {"from": [], "to": []})
        if d["entity_type"] not in sides[d["side"]]:
            sides[d["side"]].append(d["entity_type"])
    elif "rename" in change:                             # only the owner's own terms; the old name stays a synonym
        d = change["rename"]
        kind, a, b = d["kind"], d["from"], d["to"]
        syn = ext["synonyms"]
        if kind == "entity_type":
            if a not in ext["entity_types"]:
                raise KeyError(f"{a!r} is not one of your own types (the shared vocabulary cannot be renamed)")
            ext["entity_types"][b] = ext["entity_types"].pop(a)
            for lt in [*ext["link_types"].values(), *ext["link_endpoints"].values()]:
                for side in ("from", "to"):
                    lt[side] = [b if t == a else t for t in lt.get(side, [])]
            syn["entity_types"] = {**{k: (b if v == a else v) for k, v in syn.get("entity_types", {}).items()}, a: b}
        elif kind == "link_type":
            if a not in ext["link_types"]:
                raise KeyError(f"{a!r} is not one of your own relations (the shared vocabulary cannot be renamed)")
            ext["link_types"][b] = ext["link_types"].pop(a)
            if a in ext["link_endpoints"]:
                ext["link_endpoints"][b] = ext["link_endpoints"].pop(a)
            syn["link_types"] = {**{k: (b if v == a else v) for k, v in syn.get("link_types", {}).items()}, a: b}
        elif kind == "attribute":
            t = (ext["entity_types"].get(d.get("type", "")) or {}).get("attributes") or {}
            if a not in t:
                raise KeyError(f"{d.get('type')}.{a} is not one of your own details (the shared vocabulary cannot "
                               f"be renamed)")
            t[b] = t.pop(a)
            syn["attributes"] = {**syn.get("attributes", {}), f"{d['type']}.{a}": b}
        else:
            raise KeyError(f"rename kind must be entity_type, link_type or attribute, not {kind!r}")
    ext["version"] = _bump(ext["version"])
    return ext


def confirm(user_id: str, proposal_id: str, edits: ProposalEdits | None = None, by: str = "user",
            final_status: str = "confirmed", proposal: Proposal | None = None) -> ConfirmOut:
    """`proposal`: a proposal not saved yet (review by exception stores it in the same commit that applies it)."""
    c = ctx(user_id)
    p = proposal if proposal is not None and proposal.id == proposal_id else load_proposal(c, proposal_id)
    if "awaiting_dedupe" in p.flags:
        raise KbError("conflict", "this proposal waits for its duplicate check",
                      "do the dedupe task (next_tasks kinds=['dedupe']) first")
    if p.status in ("confirmed", "auto_applied"):
        return ConfirmOut(**{**(p.outcome or {}), "proposal_id": p.id, "status": p.status,
                             "git_sha": _sha_for(c, p.id)})
    if p.status != "open":
        raise KbError("conflict", f"proposal {p.id} is {p.status}", "only open proposals can be confirmed")
    if p.kind == "never_store":
        raise KbError("forbidden", "a suggested never-store rule is decided by the owner on the web",
                      "tell the owner it is waiting in their review list")
    now = timeutil.now_utc()
    if p.kind == "schema":
        try:
            new_ext = _apply_schema_change(registry.load_user(c.kp.root).to_dict(), p.schema_change or {})
            registry.merge(registry.load_base(), registry.Schema.from_dict(new_ext))
        except (registry.SchemaError, KeyError) as e:
            raise KbError("validation", f"schema change cannot be applied: {e}") from None
        cs = CommitSet(user_id=user_id, reason=p.id, by=by, schema_update=new_ext)
        moved = _rename_migration(c, (p.schema_change or {}).get("rename"), cs)
        done = p.model_copy(update={"status": "confirmed", "decided_at": now, "decided_by": by,
                                    "outcome": {"migrated": moved} if moved else {}})
        cs.proposals_update = [done]
        r = _commit(c, cs)
        warnings = _after_schema(user_id, p, by)
        return ConfirmOut(proposal_id=p.id, status="confirmed", git_sha=r.sha, feed_seq_range=r.feed_seq_range,
                          warnings=warnings)
    if p.kind == "merge" and p.target:
        m = merge(user_id, p.target["keep_id"], p.target["drop_id"], p.target.get("reason"), by=by)
        out = {"merged": {"kept_id": m.kept_id, "dropped_id": m.dropped_id, "moved_link_count": m.moved_link_count}}
        save_proposals(user_id, [p.model_copy(update={"status": "confirmed", "decided_at": now, "decided_by": by,
                                                      "outcome": out})], by)
        return ConfirmOut(proposal_id=p.id, status="confirmed")
    if p.kind == "claim" and p.target:
        return _settle_claim(c, p, True, by, None)
    if (p.target or {}).get("after_schema"):
        sp = load_proposal(c, p.target["after_schema"])
        if sp.status != "confirmed":
            raise KbError("conflict", "this fact uses a relation type that is not approved yet",
                          f"confirm schema proposal {sp.id} first (it releases this fact)")
    if p.kind not in ("extraction", "correction", "import"):
        raise KbError("conflict", f"{p.kind} proposals are applied by their own tool", "use correct (same / split)")
    p2 = apply_edits(p, edits)
    a = apply_proposal(user_id, c.kp, p2, c.schema, by=by)
    outcome = {"created_entity_ids": a.created_entity_ids, "created_link_ids": a.created_link_ids,
               "closed_link_ids": a.closed_link_ids, "retracted_link_ids": a.retracted_link_ids,
               "ref_ids": a.ref_ids, "added_attributes": a.added_attributes, "attribute_claims": a.attribute_claims,
               "claim_link_ids": a.claim_link_ids, "confirmed_claims": a.confirmed_claims,
               "reinforced_link_ids": a.reinforced_link_ids, "replaced_attributes": a.replaced_attributes,
               "redated": a.redated, "created_events": a.created_events, "events_updated": a.events_updated,
               "created_series": a.created_series, "ended_series": a.ended_series,
               "alias_collisions": a.alias_collisions}
    done = p.model_copy(update={"status": final_status, "decided_at": now, "decided_by": by, "flags": a.flags,
                                "edits": edits.model_dump(exclude_defaults=True) if edits else p.edits,
                                "outcome": outcome})
    a.cs.proposals_update = [done, *_alias_merges(p, a.alias_collisions, now)]
    a.cs.refresh_summaries = True
    r = _commit(c, a.cs)
    eid = lambda ref: a.ref_ids.get(ref, ref)
    quotes = [(pl.evidence, [eid(pl.from_ref), eid(pl.to_ref)]) for pl in p2.links if not pl.hold]
    used = [*(i for _, ids in quotes for i in ids), *(eid(x) for ev in p2.proposed_events for x in ev.participants)]
    warnings = list(r.warnings) + _archive_sources(c, p.source_ids, p.id, by, quotes, used)
    return ConfirmOut(proposal_id=p.id, status=final_status, git_sha=r.sha, feed_seq_range=r.feed_seq_range,
                      warnings=warnings, **outcome)


def _alias_merges(p: Proposal, collisions: list[dict], now) -> list[Proposal]:
    """A name the AI gave an entry that is another entry's name: the pair goes on the owner's list (D-036 item 1)."""
    out, seen = [], set()
    for x in collisions:
        pair = frozenset((x["node_id"], x["other_id"]))
        if x.get("ask") and pair not in seen:
            seen.add(pair)
            out.append(Proposal(id=uuid7(), kind="merge", origin=p.origin, source_ids=p.source_ids, parent_id=p.id,
                                target={"keep_id": x["other_id"], "drop_id": x["node_id"],
                                        "reason": f"also called {x['alias']!r}, which is the other entry's name"},
                                flags=["merge_candidate", "name_taken"], created_at=now))
    return out


def _settle_claim(c: UserCtx, p: Proposal, accept: bool, by: str, reason: str | None) -> ConfirmOut:
    """The owner confirms a claim (it becomes a fact / the value) or rejects it (retracted / removed)."""
    from kb.extract.apply import _replace_attribute
    now = timeutil.now_utc()
    t = p.target
    e = _node(c, t["node_id"], follow=True) if t.get("node_id") else None
    pv = Provenance(source_id=p.source_ids[0] if p.source_ids else uuid7(), recorded_at=now, recorded_by="user",
                    evidence=("confirmed by the owner" if accept else f"rejected by the owner: {reason or ''}")[:300])
    cs = CommitSet(user_id=c.user_id, reason=p.id, by=by, refresh_summaries=True)
    if t.get("link_id"):
        from kb.extract.apply import _find_link_owner
        owner = e if e and any(l.id == t["link_id"] for l in e.links) else _find_link_owner(c.kp, t["link_id"], [])
        if owner is None:
            raise KbError("not_found", f"fact {t['link_id']} not found")
        l = next(x for x in owner.links if x.id == t["link_id"])
        if accept:
            l = l.model_copy(update={"status": Status.confirmed, "provenance": [*l.provenance, pv]})
        else:
            l = links_mod.retract(l, now, pv)
        cs.links_upsert = [l]
    else:
        e = e.model_copy(deep=True)
        if accept:
            _replace_attribute(e, t["attribute"], t["value"], now, p.id)
        elif e.claims and t["attribute"] in e.claims:
            rest = [x for x in e.claims[t["attribute"]] if x.value != t["value"]]
            e.claims = {**{k: v for k, v in e.claims.items() if k != t["attribute"]},
                        **({t["attribute"]: rest} if rest else {})} or None
        e.updated_at = now
        cs.entities_upsert, cs.reembed_entity_ids = [e], [e.id]
    status = "confirmed" if accept else "rejected"
    cs.proposals_update = [p.model_copy(update={"status": status, "decided_at": now, "decided_by": by,
                                                "edits": {"reason": reason} if reason else None})]
    r = _commit(c, cs)
    return ConfirmOut(proposal_id=p.id, status=status, git_sha=r.sha, feed_seq_range=r.feed_seq_range)


def _after_schema(user_id: str, sp: Proposal, by: str) -> list[str]:
    """A new type was approved: re-type the entries waiting as unclassified, and store facts that waited for it."""
    c = ctx(user_id)
    out = []
    change = sp.schema_change or {}
    if "add_entity_type" in change:
        name = change["add_entity_type"]["name"]
        folder = c.kp.root / "entities" / "unclassified"
        for path in sorted(folder.rglob("*.json")) if folder.exists() else []:
            e = nodes._read(path)
            if not e.tombstone and e.attributes.get("suggested_type") == name:
                try:
                    retype(user_id, e.id, name, by="job")
                    out.append(f"{e.name}: unclassified → {name}")
                except KbError as err:                 # a fact on it would break: kept unclassified, owner decides
                    out.append(f"{e.name} stays unclassified: {err.message}")
    if "add_event_kind" in change:                      # events kept as "other" take the approved kind
        from kb.schema.models import Event
        from kb.store import events as events_mod
        name = change["add_event_kind"]["name"]
        moved = [ev.model_copy(update={"kind": name, "attributes": {k: v for k, v in ev.attributes.items()
                                                                     if k != "suggested_kind"}})
                 for y in events_mod.years(c.kp) for ev in events_mod.read_year(c.kp, y)
                 if ev.kind == "other" and ev.attributes.get("suggested_kind") == name]
        if moved:
            _commit(c, CommitSet(user_id=user_id, reason=f"event kind {name}", by=by, events_append=moved))
            out.append(f"{len(moved)} event(s): other → {name}")
    c = ctx(user_id)
    for q in _open_targets(c, "extraction", lambda t: t.get("after_schema") == sp.id):
        gap = next((g for pl in q.links if (g := endpoint_gap(c, pl.type, pl.from_ref, pl.to_ref))), None)
        if gap:                                  # e.g. related_to does not allow a pet yet: suggest widening it
            w = schema_propose(user_id, {"add_link_endpoint": gap}, reason="a fact waits for it", by="job",
                               source_ids=q.source_ids)
            save_proposals(user_id, [q.model_copy(update={"target": {**(q.target or {}), "after_schema": w.proposal_id},
                                                          "flags": sorted({*q.flags, "waits_for_widening"})})], by)
            out.append(f"held fact {q.id} still waits: {gap['link_type']} must allow {gap['entity_type']} "
                       f"(suggested: {w.proposal_id})")
            continue
        try:
            confirm(user_id, q.id, by=by)
            out.append(f"held fact released: {q.id}")
        except KbError as e:
            out.append(f"held fact {q.id} still waits: {e.message}")
    return out


def endpoint_gap(c: UserCtx, link_type: str, from_id: str, to_id: str) -> dict | None:
    """The one change that lets this relation link these two entries, if only a widening is missing."""
    d = c.schema.link_types.get(link_type)
    if not d:
        return None
    for side, i in (("from", from_id), ("to", to_id)):
        try:
            t = nodes.load_node(c.kp, i).type
        except (nodes.NodeNotFound, ValueError):
            continue
        if t != "unclassified" and "*" not in d[side] and t not in d[side]:
            return {"link_type": link_type, "side": side, "entity_type": t}
    return None


def _rename_migration(c: UserCtx, d: dict | None, cs: CommitSet) -> int:
    """Stored data follows a rename in the same commit as the schema change (plan 10.2). Returns entries/facts moved."""
    if not d:
        return 0
    kind, a, b = d["kind"], d["from"], d["to"]
    if kind == "entity_type":
        cs.retype = {i: b for i, t in nodes.read_ids(c.kp).items() if t == a}
        cs.reembed_entity_ids = list(cs.retype)
        return len(cs.retype)
    seen: dict[str, Link] = {}
    for path in nodes.iter_node_paths(c.kp):           # a rare, owner-approved change: a full pass is fine
        e = nodes._read(path)
        if kind == "link_type":
            for l in e.links:
                if l.type == a:
                    seen.setdefault(l.id, l.model_copy(update={"type": b}))
        elif e.type == d["type"] and not e.tombstone and (a in e.attributes or a in (e.claims or {})):
            attrs = {(b if k == a else k): v for k, v in e.attributes.items()}
            claims = {(b if k == a else k): v for k, v in e.claims.items()} if e.claims else e.claims
            cs.entities_upsert.append(e.model_copy(update={"attributes": attrs, "claims": claims, "links": []}))
    cs.links_upsert = list(seen.values())
    return len(cs.links_upsert) + len(cs.entities_upsert)


def retype(user_id: str, node_id: str, new_type: str, by: str = "user") -> str:
    """Give an entry a new type in place (Phase 10, plan 10.2): same id; its files, the ids map, the name index, its
    vector and the type on every fact (both ends) change in one commit."""
    c = ctx(user_id)
    old = _node(c, node_id)
    if new_type not in c.schema.entity_types or new_type == "unclassified":
        raise KbError("validation", f"unknown type {new_type!r}")
    if old.type == new_type:
        return old.id
    now = timeutil.now_utc()
    attrs = {k: v for k, v in old.attributes.items() if k != "suggested_type"}
    known = c.schema.entity_types[new_type].get("attributes", {})
    free = {**old.free_attributes, **{k: v for k, v in attrs.items() if k not in known}}
    new = old.model_copy(update={"type": new_type, "attributes": {k: v for k, v in attrs.items() if k in known},
                                 "free_attributes": free, "updated_at": now,
                                 "schema_version": c.schema.schema_version})
    try:
        _commit(c, CommitSet(user_id=user_id, reason=f"retype {old.id} {old.type} → {new_type}", by=by,
                             retype={old.id: new_type}, entities_upsert=[new], reembed_entity_ids=[old.id],
                             refresh_summaries=True))
    except KbError as e:
        if "breaks a fact" in e.message:
            raise KbError("conflict", e.message, "widen the relation first (schema_propose add_link_endpoint)") \
                from None
        raise
    return old.id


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
    if p.kind == "never_store":
        raise KbError("forbidden", "a suggested never-store rule is decided by the owner on the web",
                      "tell the owner it is waiting in their review list")
    if p.kind == "claim" and p.target:
        _settle_claim(c, p, False, by, reason)
        return RejectOut(proposal_id=p.id, status="rejected")
    if p.kind == "merge" and p.target:
        reject_merge(user_id, p.target["keep_id"], p.target["drop_id"], reason or "the owner says they are different",
                     by=by)
        save_proposals(user_id, [p.model_copy(update={"status": "rejected", "decided_at": timeutil.now_utc(),
                                                      "decided_by": by})], by)
        return RejectOut(proposal_id=p.id, status="rejected")
    now = timeutil.now_utc()
    done = p.model_copy(update={"status": "rejected", "decided_at": now, "decided_by": by,
                                "edits": {"reason": reason} if reason else None})
    tc = None
    if save_test_case and p.kind in ("extraction", "correction"):
        tc = TestCase(id=uuid7(), kind="correction" if p.kind == "correction" else "extraction",
                      source_ids=p.source_ids, expected={"rejected": True, "reason": reason, "proposal": dump(p)},
                      created_from=p.id, schema_version=c.schema.schema_version,
                      prompt_version=p.prompt_version or "none", created_at=now)
    waiting = [q.model_copy(update={"status": "rejected", "decided_at": now, "decided_by": by,
                                    "edits": {"reason": f"waited for {p.id}, which was rejected"}})
               for q in _open_targets(c, "extraction", lambda t: t.get("after_schema") == p.id)] \
        if p.kind == "schema" else []
    _commit(c, CommitSet(user_id=user_id, reason=p.id, by=by, proposals_update=[done, *waiting],
                         tests_upsert=[tc] if tc else []))
    still_open = {sid for q in _open_proposals(c) for sid in q.source_ids}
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
    from kb import contexts
    cx = contexts.load(c.kp)
    if contexts.entity_context(cx, keep) != contexts.entity_context(cx, drop):         # D-044 item 3
        raise KbError("conflict", f"{keep.name} and {drop.name} are in different contexts "
                      f"({contexts.entity_context(cx, keep)}, {contexts.entity_context(cx, drop)})",
                      "entries in two contexts are linked, not merged: use same_person")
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
            twin = twin.model_copy(update={"provenance": [*twin.provenance, *l.provenance],
                                           "provenance_dropped": _dropped(twin, l)})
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
    claims = {k: list(v) for k, v in (keep.claims or {}).items()}
    for k, v in (drop.claims or {}).items():
        claims[k] = [*claims.get(k, []), *(x for x in v if x.value not in {y.value for y in claims.get(k, [])})]
    new_keep = keep.model_copy(update={"aliases": aliases, "attributes": attrs, "free_attributes": free,
                                       "claims": claims or None,
                                       "encounter_summary": [*keep.encounter_summary, *drop.encounter_summary],
                                       "provenance": [*keep.provenance, *drop.provenance],
                                       "provenance_dropped": _dropped(keep, drop), "updated_at": now})
    new_drop = drop.model_copy(update={"tombstone": True, "merged_into": keep.id, "updated_at": now})
    existing = [x for x in _identity_links(c) if {x.a_id, x.b_id} == {keep.id, drop.id} and x.relation == "same_as"]
    ident = [x.model_copy(update={"status": "confirmed", "decided_at": now}) for x in existing] or [
        IdentityLink(id=uuid7(), a_id=keep.id, b_id=drop.id, relation="same_as", confidence=1.0, status="confirmed",
                     reason=reason or "merged by owner", created_at=now, decided_at=now)]
    prop = Proposal(id=pid, kind="merge", origin="user", source_ids=[], status="confirmed", created_at=now,
                    decided_at=now, decided_by=by, edits={"keep_id": keep.id, "drop_id": drop.id, "reason": reason},
                    outcome={"moved_link_count": moved, "deduplicated_link_count": dedup,
                             "removed_self_link_count": selfl})
    held = [q.model_copy(update={"status": "superseded", "decided_at": now, "decided_by": by,
                                 "outcome": {"merged_by": pid}})
            for q in _open_targets(c, "merge", lambda t: {t.get("keep_id"), t.get("drop_id")} == {keep.id, drop.id})]
    held += [q.model_copy(update={"target": {**q.target, "node_id": keep.id}})       # claims now about keep
             for q in _open_targets(c, "claim", lambda t: t.get("node_id") == drop.id)]
    _commit(c, CommitSet(user_id=user_id, reason=pid, by=by, entities_upsert=[new_keep, new_drop],
                         links_detach=detach, links_upsert=upsert, identity_links_upsert=ident,
                         proposals_update=[prop, *held], refresh_summaries=True))
    return MergeOut(proposal_id=pid, kept_id=keep.id, dropped_id=drop.id, moved_link_count=moved,
                    deduplicated_link_count=dedup, removed_self_link_count=selfl)


# ---------------------------------------------------------------- undo (Phase 4.6, D-030 item 6)
class UndoOut(BaseModel):
    proposal_id: str
    status: str
    retracted_link_ids: list[str] = Field(default_factory=list)
    reopened_link_ids: list[str] = Field(default_factory=list)
    hidden_entity_ids: list[str] = Field(default_factory=list)
    removed_attributes: list[str] = Field(default_factory=list)
    withdrawn_proposal_ids: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


def undo_proposal(user_id: str, proposal_id: str, by: str = "user") -> UndoOut:
    """Undo everything one stored extraction added, in one commit; nothing is deleted (history and git keep it)."""
    from kb.extract.apply import _find_link_owner
    c = ctx(user_id)
    p = load_proposal(c, proposal_id)
    if p.status == "undone":
        return UndoOut(proposal_id=p.id, status="undone")
    if p.status not in ("auto_applied", "confirmed") or p.kind not in ("extraction", "correction", "import"):
        raise KbError("conflict", f"only a stored extraction can be undone (this is a {p.status} {p.kind})")
    o, now = p.outcome or {}, timeutil.now_utc()
    source = p.source_ids[0] if p.source_ids else None
    pv = Provenance(source_id=source or uuid7(), recorded_at=now, recorded_by="user", evidence=f"undone: {p.id}")
    ids = {*o.get("created_entity_ids", []), *o.get("ref_ids", {}).values(), *o.get("added_attributes", {}),
           *(x["node_id"] for x in o.get("replaced_attributes", [])),
           *(x["node_id"] for x in o.get("attribute_claims", [])),
           *(x["node_id"] for x in o.get("confirmed_claims", []) if x.get("node_id"))}
    ents: dict[str, Entity] = {}
    for i in ids:
        try:
            ents[i] = nodes.load_node(c.kp, i, follow_merges=False).model_copy(deep=True)
        except nodes.NodeNotFound:
            pass
    out = UndoOut(proposal_id=p.id, status="undone")
    links: dict[str, Link] = {}
    if {"removed_entry", "removed_message"} & set(p.flags):            # a removal (Phase 13): put it back
        from kb.services.remove import undo_removal
        out.notes += undo_removal(c, p, links, ents, now)

    def link(lid):
        if lid in links:
            return links[lid]
        owner = _find_link_owner(c.kp, lid, list(ents.values()))
        return next((l for l in owner.links if l.id == lid), None) if owner else None

    for lid in o.get("created_link_ids", []):
        l = link(lid)
        if l is not None and l.status != Status.retracted:
            links[lid] = links_mod.retract(l, now, pv)
            out.retracted_link_ids.append(lid)
    for lid in o.get("closed_link_ids", []):
        l = link(lid)
        if l is not None:
            links[lid] = l.model_copy(update={"valid_to": None, "provenance": [*l.provenance, pv]})
            out.reopened_link_ids.append(lid)
    for x in o.get("redated", []):                                     # dates the owner corrected: back
        l = link(x["link_id"])
        if l is not None:
            links[l.id] = l.model_copy(update={"valid_from": x["old"][0], "valid_to": x["old"][1],
                                               "provenance": [*l.provenance, pv]})
            out.reopened_link_ids.append(l.id)
    for lid in o.get("retracted_link_ids", []):
        l = link(lid)
        if l is not None:
            links[lid] = l.model_copy(update={"status": Status.confirmed, "expired_at": None,
                                              "provenance": [*l.provenance, pv]})
            out.reopened_link_ids.append(lid)
    for x in [*o.get("confirmed_claims", []), *({"link_id": i} for i in o.get("reinforced_link_ids", []))]:
        l = link(x["link_id"]) if x.get("link_id") else None
        if l is not None:
            rest = [v for v in l.provenance if v.source_id != source] or l.provenance[:1]
            links[l.id] = l.model_copy(update={"provenance": rest, **(
                {"status": Status.proposed} if x in o.get("confirmed_claims", []) else {})})
    for eid, keys in o.get("added_attributes", {}).items():
        e = ents.get(eid)
        for k in keys if e else []:
            e.attributes.pop(k, None)
            e.free_attributes.pop(k, None)
            out.removed_attributes.append(f"{e.name}.{k}")
    for ra in o.get("replaced_attributes", []):                          # the owner's corrections: old value back
        e = ents.get(ra["node_id"])
        if e is None:
            continue
        k = ra["attribute"]
        hist = e.free_attributes.get("_history", {}).get(k, [])
        if hist and hist[-1].get("by") == p.id:
            hist.pop()
        (e.free_attributes if k in e.free_attributes else e.attributes)[k] = ra["old"]
        out.removed_attributes.append(f"{e.name}.{k} (back to {ra['old']!r})")
    for ac in o.get("attribute_claims", []):
        e = ents.get(ac["node_id"])
        if e and e.claims and ac["attribute"] in e.claims:
            rest = [x for x in e.claims[ac["attribute"]] if x.proposal_id != p.id]
            e.claims = {**{k: v for k, v in e.claims.items() if k != ac["attribute"]},
                        **({ac["attribute"]: rest} if rest else {})} or None
            out.removed_attributes.append(f"{e.name}.{ac['attribute']} (claim)")
    for eid in o.get("created_entity_ids", []):
        e = ents.get(eid)
        if e is None:
            continue
        live = [l for l in e.links if (links.get(l.id) or l).status != Status.retracted]
        if not live:
            e.tombstone = True
            out.hidden_entity_ids.append(eid)
    if o.get("confirmed_claims"):
        out.notes.append("claims this message had confirmed are unconfirmed again")
    children = [q.model_copy(update={"status": "superseded", "decided_at": now, "decided_by": by,
                                     "outcome": {"undone_with": p.id}})
                for q in _open_proposals(c) if q.parent_id == p.id]
    unconfirmed = {x["link_id"] for x in o.get("confirmed_claims", []) if x.get("link_id")}
    details = {(x["node_id"], x["attribute"], str(x["value"])) for x in o.get("confirmed_claims", [])
               if x.get("attribute")}
    reopened = [q.model_copy(update={"status": "open", "decided_at": None, "decided_by": None, "outcome": None})
                for q in _all_proposals(c) if q.kind == "claim" and q.status == "superseded"
                and ((q.target or {}).get("link_id") in unconfirmed or
                     ((q.target or {}).get("node_id"), (q.target or {}).get("attribute"),
                      str((q.target or {}).get("value"))) in details)]       # back on the owner's list
    from kb.schema.models import AttributeClaim
    for q in reopened:                                                     # a detail claim: the claim comes back
        tg = q.target or {}
        e = ents.get(tg.get("node_id"))
        if not tg.get("attribute") or e is None:
            continue
        k = tg["attribute"]
        if k not in o.get("added_attributes", {}).get(e.id, []):          # it had replaced a value: restore it
            hist = e.free_attributes.get("_history", {}).get(k, [])
            if hist:
                old = hist.pop()
                (e.free_attributes if k in e.free_attributes else e.attributes)[k] = old["value"]
        e.claims = {**(e.claims or {}), k: [*(e.claims or {}).get(k, []), AttributeClaim(
            value=tg["value"], source_id=q.source_ids[0] if q.source_ids else uuid7(), recorded_at=now,
            proposal_id=q.parent_id)]}
        if e.id not in out.hidden_entity_ids:
            out.removed_attributes.append(f"{e.name}.{k} (back to a claim)")
    out.withdrawn_proposal_ids = [q.id for q in children]
    if reopened:
        out.notes.append(f"{len(reopened)} claim(s) wait for you again")
    children += reopened
    touched = [e.model_copy(update={"updated_at": now}) for e in ents.values()
               if e.id in {*o.get("added_attributes", {}), *out.hidden_entity_ids, *o.get("removed_entity_ids", []),
                           *(x["node_id"] for x in o.get("attribute_claims", [])),
                           *(x["node_id"] for x in o.get("confirmed_claims", []) if x.get("attribute")),
                           *(x["node_id"] for x in o.get("replaced_attributes", []))}]
    if p.kind == "correction":                                             # its disputed marks go too
        from kb.content import disputed as disputed_mod
        if disputed_mod.unmark_by(c.cp, p.id):
            out.notes.append("messages marked disputed by this correction are no longer disputed")
    from kb.schema.models import Event
    events = [Event.model_validate({**x, "status": "withdrawn"}) for x in o.get("created_events", [])] + \
        [Event.model_validate(x) for x in o.get("events_updated", [])]          # plans settled: back to planned
    if events:
        out.notes.append(f"{len(events)} event(s) withdrawn or restored")
    from kb.schema.models import Series
    series = [Series.model_validate({**x, "status": "withdrawn"}) for x in o.get("created_series", [])] + \
        [Series.model_validate(x) for x in o.get("ended_series", [])]             # replaced schedules: back
    if series:
        out.notes.append(f"{len(series)} schedule(s) withdrawn or restored")
    done = p.model_copy(update={"status": "undone", "decided_at": now, "decided_by": by})
    _commit(c, CommitSet(user_id=user_id, reason=p.id, by=by, entities_upsert=touched, events_append=events,
                         series_upsert=series,
                         links_upsert=list(links.values()), proposals_update=[done, *children],
                         reembed_entity_ids=[e.id for e in touched if not e.tombstone], refresh_summaries=True))
    return out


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
    for p in _open_proposals(c):
        if p.kind == "merge" and p.target and {p.target.get("keep_id"), p.target.get("drop_id")} == {a.id, b.id}:
            superseded.append(p.model_copy(update={"status": "superseded", "decided_at": now, "decided_by": by,
                                                   "outcome": {"different": True}}))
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


SCHEMA_KINDS = ("add_entity_type", "add_attribute", "add_link_type", "add_event_kind", "add_link_endpoint", "rename")


def schema_propose(user_id: str, change: dict, reason: str | None = None, by: str = "user",
                   source_ids: list[str] | None = None) -> SchemaProposeOut:
    c = ctx(user_id)
    kinds = [k for k in SCHEMA_KINDS if k in change]
    if len(kinds) != 1:
        raise KbError("validation", f"change must contain exactly one of {', '.join(SCHEMA_KINDS)}")
    if kinds[0] == "add_link_endpoint":
        d = change["add_link_endpoint"] or {}
        lt = c.schema.link_types.get(d.get("link_type", ""))
        if lt is None or d.get("side") not in ("from", "to") or d.get("entity_type") not in c.schema.entity_types:
            raise KbError("validation", "add_link_endpoint needs an existing link_type, side from|to and an existing "
                                        "entity_type")
        if "*" in lt[d["side"]] or d["entity_type"] in lt[d["side"]]:
            raise KbError("conflict", f"{d['link_type']} already allows {d['entity_type']} at its {d['side']} end")
    if kinds[0] == "rename":
        d = change["rename"] or {}
        pool = {"entity_type": c.schema.entity_types, "link_type": c.schema.link_types,
                "attribute": c.schema.entity_types.get(d.get("type", ""), {}).get("attributes", {})}.get(d.get("kind"))
        if pool is not None and d.get("to") in pool:
            raise KbError("conflict", f"{d.get('to')!r} is already in use")
        if not re.fullmatch(r"[a-z][a-z0-9_]*", str(d.get("to", ""))):
            raise KbError("validation", "the new name must be lower_case_with_underscores")
    try:
        candidate = _apply_schema_change(registry.load_user(c.kp.root).to_dict(), change)
        registry.merge(registry.load_base(), registry.Schema.from_dict(candidate))
    except (registry.SchemaError, KeyError, TypeError) as e:
        raise KbError("validation", f"invalid schema change: {e}") from None
    name = (change[kinds[0]] or {}).get("name") if kinds[0] != "add_attribute" else None
    if kinds[0] == "add_entity_type" and name in c.schema.entity_types:
        raise KbError("conflict", f"type {name!r} already exists")
    if kinds[0] == "add_event_kind" and name in c.schema.event_kinds:
        raise KbError("conflict", f"event kind {name!r} already exists")
    preview = f"+ {kinds[0]}: {change[kinds[0]]}"
    for p in _open_proposals(c):                 # D-015: suggestions of the same new type collect into one approval
        if p.status == "open" and p.kind == "schema" and p.schema_change == change:
            return SchemaProposeOut(proposal_id=p.id, preview=preview, joined_existing=True)
    now = timeutil.now_utc()
    flag = {"add_entity_type": "new_entity_type", "add_event_kind": "new_event_kind",
            "add_link_endpoint": "widen_relation", "rename": "rename"}.get(kinds[0], "schema_change")
    prop = Proposal(id=uuid7(), kind="schema", origin="user" if by == "user" else "job",
                    source_ids=list(source_ids or []), flags=[flag], created_at=now,
                    schema_change=change, edits={"reason": reason} if reason else None)
    _commit(c, CommitSet(user_id=user_id, reason=prop.id, by=by, proposals_update=[prop]))
    return SchemaProposeOut(proposal_id=prop.id, preview=preview)


class CorrectOut(BaseModel):
    proposal_id: str | None = None
    status: str


_ATTR_EDIT = re.compile(r"^\s*([A-Za-z_][\w]*)\s*=\s*(.+?)\s*$")


def correct(user_id: str, text: str, answer_id: str | None = None, node_id: str | None = None,
            by: str = "user", changes: dict | None = None):
    """Phase 6: with `changes` (correction_schema), checked and applied at once (D-032). Without them: the Phase 2
    attribute form ('job=nurse' on a node) still makes a proposal; the classify task arrives in Phase 6 step 4."""
    c = ctx(user_id)
    if not answer_id and not node_id and changes is None:
        raise KbError("validation", "give answer_id or node_id")
    from kb.services import key_reach
    key_reach.check_entries_named(c, node_id, changes)       # an app's contexts (D-057 step 4)
    if changes is not None:
        from kb.correct import apply as apply_mod
        from kb.correct import changes as ch
        from kb.retrieve.answers import get_answer
        answer = get_answer(user_id, answer_id) if answer_id else None
        try:
            parsed = ch.Changes.model_validate(changes)
        except Exception as e:
            raise KbError("validation", f"the changes do not fit the format: {str(e).splitlines()[0]}",
                          "see the correct tool's description for the format") from None
        return apply_mod.apply(user_id, text, ch.check(user_id, parsed, answer, node_id), answer, node_id)
    m = _ATTR_EDIT.match(text)
    if node_id and m:                                   # shorthand 'key=value' on an entry: set that detail now
        from kb.correct import apply as apply_mod
        from kb.correct import changes as ch
        parsed = ch.Changes.model_validate({"operations": [{"op": "set_detail", "node_id": node_id,
                                                            "key": m.group(1), "value": m.group(2)}]})
        return apply_mod.apply(user_id, text, ch.check(user_id, parsed, None, node_id), None, node_id)
    from kb.correct import classify                     # free words: a task works out the operations
    from kb.retrieve.ask import AskOut
    return AskOut(tasks=[classify.create(user_id, text, answer_id, node_id)],
                  how_to="Do the classify_correction task and submit_task the operations; the reply's "
                         "refs.correction shows what changed (or the question to put to the owner).")
