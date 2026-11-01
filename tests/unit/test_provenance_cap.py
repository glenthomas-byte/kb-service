"""D-039 item 1 (plan 13.10): a fact keeps its first source, the owner's own and the latest 10; the rest are counted.
Rebuild trims files written before the cap."""
from kb.extract import review_split
from kb.ids import uuid7
from kb.ingest.raw import RawItem
from kb.schema.models import Proposal, ProposedEntity, ProposedLink, Provenance, Resolution
from kb.services import context, read
from kb.services.ingest import ingest
from kb.store import files, links, nodes
from kb.store.commit import commit
from kb.store.layout import KnowledgePaths
from kb.store.rebuild import rebuild
from tests.conftest import NOW, cs, ent, link


def _p(by="extract"):
    return Provenance(source_id=uuid7(), recorded_at=NOW, recorded_by=by)


def test_trim_keeps_first_owner_and_latest():
    ps = [_p() for _ in range(8)] + [_p("user")] + [_p() for _ in range(12)]
    kept, dropped = links.trim_provenance(ps, None, 10)
    assert kept == [ps[0], ps[8], *ps[-10:]]
    assert dropped == 9
    assert links.stated(kept, dropped) == 20
    again, dropped2 = links.trim_provenance(kept, dropped, 10)      # stable once trimmed
    assert again is kept and dropped2 == 9
    few = ps[:11]
    assert links.trim_provenance(few, None, 10) == (few, None)


def _m(e):
    return ProposedEntity(ref=e.id, type=e.type, name=e.name, resolution=Resolution(decision="match", matched_id=e.id))


def test_fact_stated_by_many_messages(user, emb):
    context.set_embedder(emb)
    me, dev = ent("person", "Glen Thomas", aliases=["me"]), ent("person", "Dev Patel")
    commit(cs(user, entities_upsert=[me, dev]), embedder=emb)
    for i in range(15):
        sid = ingest(user, [RawItem(text=f"Lunch with Dev Patel, week {i}.")]).items[0].source_id
        review_split.store(user, Proposal(
            id=uuid7(), kind="extraction", source_ids=[sid], created_at=NOW, entities=[_m(me), _m(dev)],
            links=[ProposedLink(from_ref=me.id, type="knows", to_ref=dev.id, evidence="Lunch with Dev Patel",
                                confidence=0.95)]))
    kp = KnowledgePaths.for_user(user)
    for end in (me, dev):                                       # both copies trimmed the same way
        knows = [l for l in nodes.load_node(kp, end.id).links if l.type == "knows"]
        assert len(knows) == 1
        assert len(knows[0].provenance) == 11 and knows[0].provenance_dropped == 4
        assert links.stated(knows[0].provenance, knows[0].provenance_dropped) == 15
    assert read.get_node(user, dev.id).provenance_summary.source_count >= 15


def test_rebuild_trims_older_files(user, emb):
    a, b = ent("person", "Ana Kim"), ent("person", "Ben Ode")
    l = link(a, "knows", b)
    commit(cs(user, entities_upsert=[a, b], links_upsert=[l]), embedder=emb)
    kp = KnowledgePaths.for_user(user)
    long = [*l.provenance, *(_p() for _ in range(30))]
    for e in (a, b):                                            # as written before the cap existed
        cur = nodes.load_node(kp, e.id)
        cur.links = [x.model_copy(update={"provenance": long}) for x in cur.links]
        files.write_atomic(nodes.locate(kp, e.id), files.to_json_bytes(cur))
    assert len(nodes.load_node(kp, a.id).links[0].provenance) == 31
    rebuild(user, embedder=emb)
    for e in (a, b):
        x = nodes.load_node(kp, e.id).links[0]
        assert len(x.provenance) == 11                          # the first + the latest 10
        assert x.provenance[0] == l.provenance[0] and x.provenance_dropped == 20
