"""Word index (plan 3.3): tantivy at content/indexes/text/, one document per passage of every source in every tier.

Derived: rebuilt from the source files alone. Writes happen under the content lock (commit_content, rebuild), so
there is only ever one writer. Noise sources are left out."""
import shutil
import threading
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import tantivy

from kb import timeutil
from kb.content.chunks import passages
from kb.schema.models import Source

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


def _schema() -> tantivy.Schema:
    sb = tantivy.SchemaBuilder()
    for f in ("chunk_id", "source_id", "channel", "domain", "tier", "entity_ids"):
        sb.add_text_field(f, stored=True, tokenizer_name="raw")
    sb.add_text_field("text", stored=True)                       # default tokenizer: lowercased words, BM25
    sb.add_date_field("received_at", stored=True, indexed=True, fast=True)
    return sb.build()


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
                    "received_at": timeutil.to_utc(s.received_at)})
    return out


class TextIndex:
    def __init__(self, path: Path):
        self.path = path
        with _open_lock:
            ix = _open.get(path)
            if ix is None:
                path.mkdir(parents=True, exist_ok=True)
                ix = tantivy.Index(_schema(), path=str(path))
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
    def search(self, query: str, since: datetime | None = None, until: datetime | None = None,
               channels: list[str] | None = None, domain: str | None = None, source_ids: list[str] | None = None,
               entity_ids: list[str] | None = None, tiers: list[str] | None = None, limit: int = 20) -> list[TextHit]:
        """Best-matching passages for the words in `query` (BM25), filters applied before ranking."""
        self.ix.reload()
        text_q, _errors = self.ix.parse_query_lenient(query, ["text"])
        must = [text_q]
        T = tantivy.Query
        if since or until:
            must.append(T.range_query(self.schema, "received_at", tantivy.FieldType.Date,
                                      timeutil.to_utc(since) if since else None,
                                      timeutil.to_utc(until) if until else None))
        for field, values in (("channel", [c.lower() for c in channels or []]), ("source_id", source_ids),
                              ("entity_ids", entity_ids), ("tier", tiers), ("domain", [domain] if domain else [])):
            if values:
                must.append(T.term_set_query(self.schema, field, list(values)))
        q = T.boolean_query([(tantivy.Occur.Must, x) for x in must]) if len(must) > 1 else text_q
        searcher = self.ix.searcher()
        hits = searcher.search(q, limit).hits
        if not hits:
            return []
        snip = tantivy.SnippetGenerator.create(searcher, text_q, self.schema, "text")
        snip.set_max_num_chars(SNIPPET_CHARS)
        out = []
        for score, addr in hits:
            d = searcher.doc(addr)
            out.append(TextHit(chunk_id=d["chunk_id"][0], source_id=d["source_id"][0], score=round(score, 4),
                               snippet=snip.snippet_from_doc(d).to_html()))
        return out

    def count(self) -> int:
        self.ix.reload()
        return self.ix.searcher().num_docs


def reset(path: Path) -> None:
    """Delete the index (rebuild); the next TextIndex(path) starts empty."""
    with _open_lock:
        _open.pop(path, None)
    if path.exists():
        shutil.rmtree(path)
