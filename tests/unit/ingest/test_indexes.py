"""Phase 3 step 2: indexes on arrival — word index, meaning index for every tier, mentions index (plan 3.3)."""
from datetime import datetime, timezone

import pytest

from kb.content import mentions as mentions_mod
from kb.content import sources as src_mod
from kb.content import store as content_store
from kb.content.layout import ContentPaths
from kb.content.store import ContentCommitSet, commit_content
from kb.ingest.raw import RawItem
from kb.schema.models import Participant, SourceMention
from kb.services import context, review
from kb.services.ingest import ingest
from kb.store import feed as feed_mod
from kb.store.commit import commit
from kb.store.layout import KnowledgePaths
from kb.store.rebuild import rebuild
from tests.conftest import cs, ent

D = lambda *a: datetime(*a, tzinfo=timezone.utc)


class CountingEmbedder:
    """Wraps the test embedder and counts the texts it was asked to embed."""
    def __init__(self, inner):
        self.inner, self.texts = inner, []
        self.model_name, self.dimensions = inner.model_name, inner.dimensions

    def embed(self, texts):
        self.texts += list(texts)
        return self.inner.embed(texts)


@pytest.fixture
def setup(user, emb):
    context.set_embedder(emb)
    e = {"dana": ent("person", "Dana Whitfield", aliases=["Dana"]), "dev": ent("person", "Dev Patel"),
         "devin": ent("person", "Devin"), "league": ent("group", "Tuesday night basketball league")}
    commit(cs(entities_upsert=list(e.values())), embedder=emb)
    r = ingest(user, [
        RawItem(channel="slack", text="Dev's daughter Maya starts kindergarten in September.",
                received_at=D(2026, 9, 1), author=Participant(name="Dev Patel")),
        RawItem(channel="email", text="Budget review moved to Thursday. Dana will send the deck.",
                received_at=D(2026, 9, 20)),
        RawItem(channel="chat", text="Devin said the Tuesday night basketball league starts back in October.",
                received_at=D(2026, 10, 2)),
    ])
    return e, [i.source_id for i in r.items], ContentPaths.for_user(user)


def _move(user, emb, sid, **update):
    cp = ContentPaths.for_user(user)
    s = src_mod.load(cp, sid).model_copy(update=update)
    commit_content(ContentCommitSet(user_id=user, reason="test move", by="job", sources_put=[s]), embedder=emb)


# ---------------------------------------------------------------- word index
def test_word_index_finds_messages_in_the_inbox(user, setup):
    _, ids, cp = setup
    words = content_store.text_index(cp)
    hits = words.search("kindergarten")
    assert [h.source_id for h in hits] == [ids[0]] and "<b>kindergarten</b>" in hits[0].snippet
    assert hits[0].chunk_id == f"{ids[0]}:0"
    assert {h.source_id for h in words.search("basketball OR budget")} == {ids[1], ids[2]}
    assert words.search('unbalanced "quote (and ( brackets') == []          # odd input never raises


def test_word_index_filters(user, setup):
    e, ids, cp = setup
    words = content_store.text_index(cp)
    q = "dev OR dana OR devin OR basketball OR kindergarten"
    assert {h.source_id for h in words.search(q, channels=["SLACK", "chat"])} == {ids[0], ids[2]}
    assert {h.source_id for h in words.search(q, since=D(2026, 9, 15))} == {ids[1], ids[2]}
    assert {h.source_id for h in words.search(q, until=D(2026, 9, 15))} == {ids[0]}
    assert {h.source_id for h in words.search(q, entity_ids=[e["league"].id])} == {ids[2]}
    assert {h.source_id for h in words.search(q, source_ids=[ids[1]])} == {ids[1]}
    assert words.search(q, tiers=["archive"]) == []


def test_word_index_follows_tier_moves_and_noise(user, emb, setup):
    _, ids, cp = setup
    words = content_store.text_index(cp)
    _move(user, emb, ids[0], tier="archive")
    assert [h.source_id for h in words.search("kindergarten", tiers=["archive"])] == [ids[0]]
    assert words.search("kindergarten", tiers=["inbox"]) == []
    _move(user, emb, ids[1], tier="archive", noise=True)
    assert words.search("budget") == []                              # noise is left out of search
    assert words.count() == 2


# ---------------------------------------------------------------- meaning index
def test_passages_are_searchable_in_every_tier_and_embedded_once(user, emb, setup):
    _, ids, cp = setup
    vec = content_store.vectors(cp, emb)
    q = emb.embed(["Dev's daughter Maya starts kindergarten in September."])[0]
    assert vec.search_chunks(q, k=1, years=[2026])[0]["source_id"] == ids[0]     # still in the inbox
    counting = CountingEmbedder(emb)
    _move(user, counting, ids[0], tier="staged")
    _move(user, counting, ids[0], tier="archive")
    assert counting.texts == []                                       # same passages: nothing re-embedded
    assert vec.search_chunks(q, k=1, years=[2026])[0]["source_id"] == ids[0]
    _move(user, counting, ids[1], tier="archive", noise=True)
    assert all(h["source_id"] != ids[1] for h in vec.search_chunks(q, k=10))


# ---------------------------------------------------------------- mentions index
def test_mentions_index_lists_an_entitys_messages(user, setup):
    e, ids, cp = setup
    dev = mentions_mod.sources(cp, e["dev"].id)
    assert [(r["source_id"], r["how"], r["channel"]) for r in dev] == [(ids[0], "author", "slack")]
    assert [r["source_id"] for r in mentions_mod.sources(cp, e["dana"].id)] == [ids[1]]
    assert mentions_mod.sources(cp, e["league"].id, channels=["email"]) == []
    assert mentions_mod.sources(cp, e["dana"].id, since=D(2026, 10, 1)) == []
    assert mentions_mod.sources(cp, "nobody") == []


def test_mentions_follow_merges_and_deletions(user, setup):
    e, ids, cp = setup
    kp = KnowledgePaths.for_user(user)
    review.merge(user, e["dev"].id, e["devin"].id, "same person")
    mentions_mod.apply_knowledge_feed(cp, list(feed_mod.read_feed(kp.feed)))
    assert [r["source_id"] for r in mentions_mod.sources(cp, e["dev"].id)] == [ids[2], ids[0]]   # newest first
    assert not (cp.mentions / f"{e['devin'].id}.jsonl").exists()
    assert [r["source_id"] for r in mentions_mod.sources(cp, e["devin"].id)] == [ids[2], ids[0]]  # old id follows
    # a message arriving with the merged-away id still lands on the kept entry
    late = src_mod.load(cp, ids[1]).model_copy(update={"mentions": [
        *src_mod.load(cp, ids[1]).mentions, SourceMention(entity_id=e["devin"].id, how="triage")]})
    commit_content(ContentCommitSet(user_id=user, reason="t", by="job", sources_put=[late]),
                   embedder=context.embedder())
    assert {r["source_id"] for r in mentions_mod.sources(cp, e["dev"].id)} == set(ids)
    # applying the same feed again changes nothing (cursor)
    assert mentions_mod.apply_knowledge_feed(cp, list(feed_mod.read_feed(kp.feed))) == {"merged": 0, "tombstoned": 0}
    tomb = feed_mod.entry(feed_mod.FeedOp.entity_tombstoned, "user", D(2026, 10, 5), entity=e["dana"].id)
    feed_mod.append_feed(kp.feed, [tomb])
    mentions_mod.apply_knowledge_feed(cp, list(feed_mod.read_feed(kp.feed)))
    assert mentions_mod.sources(cp, e["dana"].id) == []


# ---------------------------------------------------------------- rebuild
def test_rebuild_regenerates_word_and_mentions_indexes(user, emb, setup):
    e, ids, cp = setup
    review.merge(user, e["dev"].id, e["devin"].id, "same person")
    _move(user, emb, ids[0], tier="archive")
    before_words = {h.chunk_id for h in content_store.text_index(cp).search("dev OR budget OR basketball")}
    rep = rebuild(user, embedder=emb)
    assert rep.text_documents == 3 and rep.mention_entities == 4      # dev, devin (before merge), dana, league
    assert {h.chunk_id for h in content_store.text_index(cp).search("dev OR budget OR basketball")} == before_words
    assert [r["source_id"] for r in mentions_mod.sources(cp, e["dev"].id)] == [ids[2], ids[0]]  # merge replayed
    assert not (cp.mentions / f"{e['devin'].id}.jsonl").exists()
    assert content_store.load_manifest(cp).cursors[mentions_mod.CURSOR]


def test_common_words_are_ignored_and_word_forms_match(user, setup):
    _, ids, cp = setup
    words = content_store.text_index(cp)
    assert words.search("what is the name of the") == []                 # only common words: nothing
    hits = [h.source_id for h in words.search("what is Maya starting?")]       # starting ~ starts
    assert hits[0] == ids[0] and set(hits) == {ids[0], ids[2]}
    assert {h.source_id for h in words.search("daughters")} == {ids[0]}


def test_index_of_another_version_is_cleared(user, setup, tmp_path):
    from kb.content import text_index as text_mod
    _, ids, cp = setup
    (cp.text_index / "VERSION").write_text("1")
    text_mod._open.pop(cp.text_index, None)
    assert content_store.text_index(cp).count() == 0                     # cleared; rebuild fills it again
    rebuild(user, embedder=context.embedder())
    assert content_store.text_index(cp).count() == 3
