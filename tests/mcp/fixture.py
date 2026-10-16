"""The evaluation fixture user (plan 2.10): small, deterministic, dated facts."""
from datetime import datetime, timezone

from kb.ids import uuid7
from kb.schema.models import Entity, Link, Provenance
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
        "denver": ("place", "Denver"), "portland": ("place", "Portland")}.items()}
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
    ]
    commit(CommitSet(user_id=user_id, reason="evaluation fixture", by="import", entities_upsert=list(e.values()),
                     links_upsert=links), embedder=embedder)
    return e
