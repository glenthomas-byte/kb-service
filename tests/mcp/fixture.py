"""The evaluation fixture user (plan 2.10): small, deterministic, dated facts."""
from datetime import datetime, timezone

from kb.ids import uuid7
from kb.schema.models import Entity, Event, Link, Proposal, Provenance, Series, Status
from kb.store.commit import CommitSet, commit

T = datetime(2026, 10, 1, tzinfo=timezone.utc)


def build(user_id: str, embedder) -> dict[str, Entity]:
    prov = Provenance(source_id=uuid7(), recorded_at=T, recorded_by="import")
    def E(t, n, **kw):
        return Entity(id=uuid7(), type=t, name=n, schema_version="1.1.0+0", created_at=T, updated_at=T, **kw)
    e = {k: E(*v[:2], **(v[2] if len(v) > 2 else {})) for k, v in {
        "me": ("person", "Glen Thomas", {"aliases": ["me"]}), "claire": ("person", "Claire"),
        "dev": ("person", "Dev"), "theo": ("person", "Theo"), "marcus": ("person", "Marcus"),
        "priya": ("person", "Priya Raman"), "dana": ("person", "Dana Whitfield"), "raj": ("person", "Raj Mehta"),
        "acme": ("organization", "Acme Corp"), "globex": ("organization", "Globex"),
        "northwind": ("organization", "Northwind"), "loomwork": ("organization", "Loomwork"),
        "freight": ("organization", "Freight Co"), "rail": ("organization", "Rail Co"),
        "league": ("group", "Tuesday basketball league"),
        "summit": ("event", "Vendor summit 2026", {"attributes": {"date": "2026-10-02"}}),
        "denver": ("place", "Denver"), "portland": ("place", "Portland"),
        "austin": ("place", "Austin"), "dallas": ("place", "Dallas"), "lena": ("person", "Lena"),
        "bookclub": ("group", "Book club"), "lenas": ("place", "Lena's place")}.items()}
    def L(a, t, b, **kw):
        return Link(id=uuid7(), from_id=e[a].id, from_type=e[a].type, type=t, to_id=e[b].id, to_type=e[b].type,
                    recorded_at=T, provenance=[prov], **kw)
    links = [
        L("me", "related_to", "claire", attributes={"relation": "sister"}), L("claire", "lives_in", "portland"),
        L("dev", "member_of", "league", attributes={"role": "player"}), L("theo", "member_of", "league"),
        L("marcus", "member_of", "league"),
        L("dev", "works_at", "freight", valid_from="2024-03", valid_to="2026-07"),
        L("dev", "works_at", "rail", valid_from="2026-07"),
        L("theo", "works_at", "loomwork", attributes={"role": "software engineer"}),
        L("raj", "works_at", "loomwork", attributes={"role": "cofounder"}),
        L("priya", "works_at", "acme", valid_to="2026-11"), L("priya", "works_at", "globex", valid_from="2026-11"),
        L("dana", "works_at", "northwind", attributes={"title": "VP Operations"}),
        L("priya", "knows", "dana", attributes={"how": "MBA at CU"}),
        L("priya", "member_of", "summit", attributes={"role": "speaker"}),
        L("summit", "part_of", "acme"), L("summit", "located_in", "denver"),
        # Phase 9: a withdrawn fact (never true), an unconfirmed claim, the book club
        L("theo", "lives_in", "austin", status=Status.retracted), L("theo", "lives_in", "dallas"),
        L("marcus", "works_at", "acme", status=Status.proposed),
        L("lena", "member_of", "bookclub", attributes={"role": "host"}), L("bookclub", "located_in", "lenas"),
    ]
    claim = next(l for l in links if l.status == Status.proposed)
    def Ev(day, *who, kind="encounter", **kw):
        return Event(id=uuid7(), kind=kind, occurred_on=day, participants=[e[w].id for w in who], provenance=prov,
                     **kw)
    events = [Ev("2026-08-11", "me", "dev", context_id=e["league"].id),
              Ev("2026-08-18", "me", "dev", context_id=e["league"].id),
              Ev("2026-09-15", "me", "dev", "theo", context_id=e["league"].id),
              Ev("2026-11-26", "me", "claire", kind="visit", title="Thanksgiving visit", status="cancelled"),
              Ev("2026-12-24", "me", "claire", kind="visit", title="Claire visiting", status="planned")]
    book = Series(id=uuid7(), title="Book club", kind="meeting", rule="monthly: 2nd thu 19:00",
                  participants=[e["me"].id, e["lena"].id], place_id=e["lenas"].id, context_id=e["bookclub"].id,
                  valid_from="2026-10", provenance=[prov], created_at=T)
    q = Proposal(id=uuid7(), kind="claim", source_ids=[prov.source_id], created_at=T, flags=["claim"],
                 target={"link_id": claim.id, "node_id": e["marcus"].id})
    commit(CommitSet(user_id=user_id, reason="evaluation fixture", by="import", entities_upsert=list(e.values()),
                     links_upsert=links, events_append=events, series_upsert=[book], proposals_update=[q]),
           embedder=embedder)
    return e
