"""Name index (plan 1.7, D-018): knowledge/indexes/names/<bucket>.json, bucket = first two characters of the
normalised name. One file read per lookup; every key lists all entities with that name or alias."""
import json
import re
import unicodedata
from pathlib import Path
from typing import Iterable

from pydantic import BaseModel
from rapidfuzz import fuzz

from kb import config
from kb.schema.models import Entity
from kb.store import files
from kb.store.layout import KnowledgePaths

SAFE = set("abcdefghijklmnopqrstuvwxyz0123456789")


class NameEntry(BaseModel):
    id: str
    type: str
    domain: str | None = None
    context: str | None = None                 # the entry's context (D-044); none → the default
    label: str
    via: str                                   # name | alias | segment | variant


def name_key(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


_QUALIFIER = re.compile(r"\s*\([^()]*\)$")


def variants(text: str) -> list[str]:
    """Shorter keys the same name goes by: without a leading "the" ("The Running Club" → "running club") and
    without a note in brackets at the end ("combine step (incrementality workflow)" → "combine step").
    Consistency test 2026-11-10: the same thing was named these ways in different runs."""
    k = name_key(text)
    out = []
    if k.startswith(("a ", "an ", "some ")):
        return out              # a description ("a freight company (Dev's employer)"): its short form fits anyone's
    bare = _QUALIFIER.sub("", k).strip()
    for v in (bare, k[4:] if k.startswith("the ") else "", bare[4:] if bare.startswith("the ") else ""):
        if v and v != k and len(v) >= 3 and v not in out:
            out.append(v)
    return out


def _safe(ch: str) -> str:
    return ch if ch in SAFE else "x" + ch.encode("utf-8").hex()


def bucket_id(key: str, split: Iterable[str] = ()) -> str:
    """'dev' → 'de'; a split bucket uses three characters ('dev'); 1-char keys pad with '_'."""
    two = _safe(key[0]) + (_safe(key[1]) if len(key) > 1 else "_")
    if two in set(split) and len(key) > 2:
        return two + _safe(key[2])
    return two


def bucket_path(kp: KnowledgePaths, key: str, split: Iterable[str] = ()) -> Path:
    return kp.names / f"{bucket_id(key, split)}.json"


def keys_for(e: Entity) -> list[tuple[str, str]]:
    """(key, via) for an entity's name, aliases, the last segment of dotted names, and their variants."""
    out: dict[str, str] = {}
    for text, via in [(e.name, "name"), *((a, "alias") for a in e.aliases)]:
        k = name_key(text)
        if not k:
            continue
        out.setdefault(k, via)
        if "." in k and not k.endswith("."):
            out.setdefault(k.rsplit(".", 1)[1], "segment")
    for text in [e.name, *e.aliases]:
        for v in variants(text):
            out.setdefault(v, "variant")
    return sorted(out.items())


def entry_for(e: Entity, via: str) -> NameEntry:
    label = (e.summary or e.name).strip().replace("\n", " ")
    domain = e.attributes.get("domain") or e.free_attributes.get("domain")
    return NameEntry(id=e.id, type=e.type, domain=domain, context=e.context, label=label[:80], via=via)


def _read_bucket(p: Path) -> dict[str, list[dict]]:
    return json.loads(p.read_text()) if p.exists() else {}


def _write_bucket(p: Path, data: dict[str, list[dict]]) -> None:
    data = {k: sorted(v, key=lambda x: x["id"]) for k, v in sorted(data.items()) if v}
    if data:
        files.write_json(p, data)
    elif p.exists():
        p.unlink()


# ---------------------------------------------------------------- reads
def _entries(kp: KnowledgePaths, key: str, split) -> list[NameEntry]:
    return [NameEntry.model_validate(x) for x in _read_bucket(bucket_path(kp, key, split)).get(key, [])]


def lookup(kp: KnowledgePaths, text: str, types: set[str] | None = None, split=()) -> list[NameEntry]:
    key = name_key(text)
    if not key:
        return []
    return [e for e in _entries(kp, key, split) if not types or e.type in types]


def lookup_many(kp: KnowledgePaths, keys: Iterable[str], split=()) -> dict[str, list[NameEntry]]:
    """Exact lookups for many keys, reading each bucket file once (cost ∝ number of keys, not store size)."""
    by_bucket: dict[Path, list[str]] = {}
    for k in {name_key(x) for x in keys if x and name_key(x)}:
        by_bucket.setdefault(bucket_path(kp, k, split), []).append(k)
    out: dict[str, list[NameEntry]] = {}
    for path, ks in by_bucket.items():
        data = _read_bucket(path)
        for k in ks:
            if k in data:
                out[k] = [NameEntry.model_validate(x) for x in data[k]]
    return out


def prefix(kp: KnowledgePaths, text: str, types: set[str] | None = None, limit: int = 20,
           split=()) -> dict[str, list[NameEntry]]:
    """Keys that start with `text` (nicknames / longer names), from the same bucket."""
    key = name_key(text)
    if len(key) < 2:
        return {}
    out: dict[str, list[NameEntry]] = {}
    for k, rows in sorted(_read_bucket(bucket_path(kp, key, split)).items()):
        if k != key and k.startswith(key):
            es = [NameEntry.model_validate(r) for r in rows if not types or r["type"] in types]
            if es:
                out[k] = es
                if len(out) >= limit:
                    break
    return out


def fuzzy(kp: KnowledgePaths, text: str, types: set[str] | None = None, min_sim: float = 0.85,
          split=()) -> list[tuple[NameEntry, float]]:
    """Near-spellings among the keys of the same bucket (typos after the first two letters)."""
    key = name_key(text)
    if len(key) < 2:
        return []
    out = []
    for k, rows in _read_bucket(bucket_path(kp, key, split)).items():
        if k == key:
            continue
        score = fuzz.ratio(key, k) / 100
        if score >= min_sim:
            out += [(NameEntry.model_validate(r), score) for r in rows if not types or r["type"] in types]
    return sorted(out, key=lambda x: (-x[1], x[0].id))


def find_by_name(kp: KnowledgePaths, name: str, type_: str | None = None, split=()) -> list[tuple[str, float, str]]:
    """(id, score, method): exact 100 → prefix 85 (possible) → fuzzy ×0.9. The type is a preference:
    if nothing of that type matches, other types come back with a lower score."""
    from kb import trace
    with trace.step("entity_match", f"look up '{name}'", key=name_key(name), type=type_ or "any",
                    bucket=bucket_path(kp, name_key(name) or "_", split).name) as st:
        out = _find_by_name(kp, name, type_, split)
        st["output"] = [{"id": i, "score": s, "method": m} for i, s, m in out]
        st["summary"] = f"{len(out)} matches" + (f" ({', '.join(sorted({m for _, _, m in out}))})" if out else "")
        return out


def _find_by_name(kp: KnowledgePaths, name: str, type_: str | None, split) -> list[tuple[str, float, str]]:
    def run(types, penalty):
        out: dict[str, tuple[float, str]] = {}
        for e in lookup(kp, name, types, split):
            out.setdefault(e.id, ((95 if e.via == "variant" else 100) * penalty, "exact" if e.via == "name" else e.via))
        if out:
            for es in prefix(kp, name, types, split=split).values():
                for e in es:
                    out.setdefault(e.id, (85 * penalty, "prefix"))
        else:
            for es in prefix(kp, name, types, split=split).values():
                for e in es:
                    out.setdefault(e.id, (85 * penalty, "prefix"))
            if not out:
                for e, s in fuzzy(kp, name, types, split=split):
                    out.setdefault(e.id, (round(s * 100 * 0.9 * penalty, 1), "fuzzy"))
        return out
    found = run({type_} if type_ else None, 1.0)
    if not found and type_:
        found = run(None, 0.9)
    return sorted(((i, s, m) for i, (s, m) in found.items()), key=lambda x: (-x[1], x[0]))


# ---------------------------------------------------------------- writes (under the knowledge lock)
def update_files(kp: KnowledgePaths, before: Entity | None, after: Entity | None, split=(),
                 pending: dict[Path, dict] | None = None) -> dict[Path, dict]:
    """Remove `before`'s keys and add `after`'s (create, rename, alias change, tombstone).
    Accumulates changed buckets in `pending` (path → bucket dict); the caller writes them."""
    pending = {} if pending is None else pending
    old = {k for k, _ in keys_for(before)} if before is not None else set()
    new = dict(keys_for(after)) if after is not None and not after.tombstone else {}
    ent_id = (after or before).id
    for k in old | set(new):
        p = bucket_path(kp, k, split)
        bucket = pending.setdefault(p, _read_bucket(p))
        rows = [r for r in bucket.get(k, []) if r["id"] != ent_id]
        if k in new:
            rows.append(entry_for(after, new[k]).model_dump(exclude_none=True))
        bucket[k] = rows
    return pending


def write_pending(pending: dict[Path, dict]) -> None:
    for p, data in pending.items():
        _write_bucket(p, data)


def update(kp: KnowledgePaths, before: Entity | None, after: Entity | None, split=()) -> None:
    write_pending(update_files(kp, before, after, split))


def build(kp: KnowledgePaths, entities: Iterable[Entity]) -> list[str]:
    """Rebuild the whole index from entities; split buckets over storage.names_bucket_max. Returns split buckets."""
    max_keys = int(config.get("storage", "names_bucket_max", default=5000))
    by_key: dict[str, list[dict]] = {}
    for e in entities:
        if e.tombstone:
            continue
        for k, via in keys_for(e):
            by_key.setdefault(k, []).append(entry_for(e, via).model_dump(exclude_none=True))
    counts: dict[str, int] = {}
    for k in by_key:
        counts[bucket_id(k)] = counts.get(bucket_id(k), 0) + 1
    split = sorted(b for b, n in counts.items() if n > max_keys)
    buckets: dict[str, dict] = {}
    for k, rows in by_key.items():
        buckets.setdefault(bucket_id(k, split), {})[k] = rows
    if kp.names.exists():
        for p in kp.names.glob("*.json"):
            p.unlink()
    for b, data in buckets.items():
        _write_bucket(kp.names / f"{b}.json", data)
    return split
