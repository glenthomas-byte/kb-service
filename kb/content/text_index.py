"""Word index (plan 3.3): tantivy at content/indexes/text/, one document per passage of every source in every tier.

Derived: rebuilt from the source files alone. Writes happen under the content lock (commit_content, rebuild), so
there is only ever one writer. Noise sources are left out.

Text is analysed in English: lowercased, accents folded, common words dropped ("the", "is", "what" …), words reduced
to their stem ("kids" → "kid"), so a question in plain words matches on the words that matter. The layout version
is kept in VERSION; an index written with another version is discarded (logged); `kb rebuild <user>` fills it again."""
import shutil
import threading
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import tantivy

from kb import timeutil
from kb.logging import get_logger
from kb.content.chunks import passages
from kb.contexts import NAMED, NO_ACCOUNT
from kb.schema.models import Source

log = get_logger(__name__)
LAYOUT_VERSION = "3"               # bump when the schema or the analyser changes
ANALYZER = "kb_en"
QUESTION_WORDS = ["what", "who", "whom", "whose", "when", "where", "which", "why", "how", "s", "did", "does", "do",
                  "done", "can", "could", "would", "should", "tell", "know", "anything", "something", "about", "me",
                  "my", "i", "we", "our", "you", "your"]
WRITER_HEAP = 15_000_000
SNIPPET_CHARS = 240

_open: dict[Path, tantivy.Index] = {}
_open_lock = threading.Lock()


@dataclass
class TextHit:
    chunk_id: str
    source_id: str
    score: float
    snippet: str
    channel: str = ""
    received_at: datetime | None = None
    tier: str = ""
    domain: str = ""
    text: str = ""                    # the whole passage
    entity_ids: list[str] | None = None   # entries the passage involves
    account: str = ""                 # the account value it is indexed under (names its context)


def _schema() -> tantivy.Schema:
    sb = tantivy.SchemaBuilder()
    for f in ("chunk_id", "source_id", "channel", "domain", "tier", "entity_ids", "account"):
        sb.add_text_field(f, stored=True, tokenizer_name="raw")
    sb.add_text_field("text", stored=True, tokenizer_name=ANALYZER)          # BM25 over analysed words
    sb.add_date_field("received_at", stored=True, indexed=True, fast=True)
    return sb.build()


def _analyzer() -> tantivy.TextAnalyzer:
    F = tantivy.Filter
    return (tantivy.TextAnalyzerBuilder(tantivy.Tokenizer.simple()).filter(F.remove_long(40)).filter(F.lowercase())
            .filter(F.ascii_fold()).filter(F.stopword("english")).filter(F.custom_stopword(QUESTION_WORDS))
            .filter(F.stemmer("english")).build())


def _open_index(path: Path) -> tuple[tantivy.Index, bool]:
    """(index, was_reset): an index of another layout version is discarded (its owner must rebuild)."""
    marker = path / "VERSION"
    reset_ = path.exists() and any(path.iterdir()) and \
        (not marker.exists() or marker.read_text().strip() != LAYOUT_VERSION)
    if reset_:
        shutil.rmtree(path)
    path.mkdir(parents=True, exist_ok=True)
    ix = tantivy.Index(_schema(), path=str(path))
    ix.register_tokenizer(ANALYZER, _analyzer())
    marker.write_text(LAYOUT_VERSION)
    return ix, reset_


def domain_of(s: Source) -> str:
    return s.classification.domain if s.classification else ""


def documents(s: Source) -> list[dict]:
    """The documents for one source; none for noise."""
    if s.noise:
        return []
    ents = sorted({m.entity_id for m in s.mentions})
    out = []
    for c in passages(s):
        out.append({"chunk_id": c.chunk_id, "source_id": s.id, "text": c.text, "channel": s.channel.lower(),
                    "domain": domain_of(s), "tier": s.tier, "entity_ids": sorted({*ents, *c.node_ids}),
                    "account": (NAMED + s.context) if s.context else (s.account or NO_ACCOUNT),   # D-056
                    "received_at": timeutil.to_utc(s.received_at)})
    return out


class TextIndex:
    def __init__(self, path: Path):
        self.path = path
        with _open_lock:
            ix = _open.get(path)
            self.was_reset = False
            if ix is None:
                ix, self.was_reset = _open_index(path)
                if self.was_reset:
                    log.warning("word index was from another version and was cleared; run kb rebuild",
                                path=str(path))
                _open[path] = ix
        self.ix = ix
        self.schema = ix.schema

    # ------------------------------------------------------------ writes (caller holds the content lock)
    def put(self, sources: list[Source], remove: list[str] = ()) -> int:
        """Replace every document of these sources (and drop `remove`) in one tantivy commit."""
        if not sources and not remove:
            return 0
        w = self.ix.writer(heap_size=WRITER_HEAP, num_threads=1)
        n = 0
        for sid in {*remove, *(s.id for s in sources)}:
            w.delete_documents_by_term("source_id", sid)
        for s in sources:
            for d in documents(s):
                w.add_document(tantivy.Document(**d))
                n += 1
        w.commit()
        w.wait_merging_threads()
        self.ix.reload()
        return n

    # ------------------------------------------------------------ reads
    def _filters(self, since, until, channels, domain, source_ids, entity_ids, tiers, chunk_ids=None,
                 accounts=None) -> list:
        T = tantivy.Query
        out = []
        if since or until:
            out.append(T.range_query(self.schema, "received_at", tantivy.FieldType.Date,
                                     timeutil.to_utc(since) if since else None,
                                     timeutil.to_utc(until) if until else None))
        for field, values in (("channel", [c.lower() for c in channels or []]), ("source_id", source_ids),
                              ("entity_ids", entity_ids), ("tier", tiers), ("domain", [domain] if domain else []),
                              ("chunk_id", chunk_ids), ("account", accounts)):
            if values is not None and field in ("source_id", "chunk_id", "entity_ids", "account") and len(values) == 0:
                out.append(T.empty_query())                       # an explicit empty list matches nothing
            elif values:
                out.append(T.term_set_query(self.schema, field, list(values)))
        return out

    @staticmethod
    def _hit(d, score: float, snippet: str) -> TextHit:
        return TextHit(chunk_id=d["chunk_id"][0], source_id=d["source_id"][0], score=round(score, 4), snippet=snippet,
                       channel=d["channel"][0], received_at=d["received_at"][0], tier=d["tier"][0],
                       domain=(d.get_all("domain") or [""])[0], text=d["text"][0],
                       entity_ids=list(d.get_all("entity_ids") or []), account=(d.get_all("account") or [""])[0])

    def search(self, query: str | None, since: datetime | None = None, until: datetime | None = None,
               channels: list[str] | None = None, domain: str | None = None, source_ids: list[str] | None = None,
               entity_ids: list[str] | None = None, tiers: list[str] | None = None, limit: int = 20,
               chunk_ids: list[str] | None = None, accounts: list[str] | None = None,
               not_accounts: list[str] | None = None) -> list[TextHit]:
        """Best-matching passages for the words in `query` (BM25), filters applied before ranking. With no query,
        every passage passing the filters, newest first. accounts / not_accounts: messages that came through (or
        not through) these accounts — a context's, D-044."""
        self.ix.reload()
        filters = self._filters(since, until, channels, domain, source_ids, entity_ids, tiers, chunk_ids, accounts)
        text_q = self.ix.parse_query_lenient(query, ["text"])[0] if query and query.strip() else None
        must = ([text_q] if text_q else []) + filters
        T = tantivy.Query
        if not must:
            q = T.all_query()
        elif len(must) == 1:
            q = must[0]
        else:
            q = T.boolean_query([(tantivy.Occur.Must, x) for x in must])
        if not_accounts:
            q = T.boolean_query([(tantivy.Occur.Must, q), (tantivy.Occur.MustNot,
                                                            T.term_set_query(self.schema, "account", not_accounts))])
        searcher = self.ix.searcher()
        if text_q is None:
            res = searcher.search(q, limit, order_by_field="received_at")
        else:
            res = searcher.search(q, limit)
        if not res.hits:
            return []
        snip = None
        if text_q is not None:
            snip = tantivy.SnippetGenerator.create(searcher, text_q, self.schema, "text")
            snip.set_max_num_chars(SNIPPET_CHARS)
        out = []
        for score, addr in res.hits:
            d = searcher.doc(addr)
            text = snip.snippet_from_doc(d).to_html() if snip else d["text"][0][:SNIPPET_CHARS]
            out.append(self._hit(d, float(score) if text_q is not None else 0.0, text or d["text"][0][:SNIPPET_CHARS]))
        return out

    def count(self) -> int:
        self.ix.reload()
        return self.ix.searcher().num_docs


def forget_under(root: Path) -> None:
    """Drop the open indexes under `root` (a memory being moved or its locked folder closed, D-060): they read their
    files through memory maps, which break when the files go away; the next TextIndex opens them afresh."""
    root = Path(root)
    with _open_lock:
        for p in [p for p in _open if p == root or root in p.parents]:
            _open.pop(p, None)


def reset(path: Path) -> None:
    """Delete the index (rebuild); the next TextIndex(path) starts empty."""
    with _open_lock:
        _open.pop(path, None)
    if path.exists():
        shutil.rmtree(path)
