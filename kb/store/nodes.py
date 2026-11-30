"""Entity (node) files (plan 1.5): knowledge/entities/<type>/<id>.json (+ <id>.links.jsonl). The readable page is
built when asked for (`page`), not stored (D-051).

A link is stored on both endpoint files. Nodes with more than `storage.inline_links_max` links keep them in
<id>.links.jsonl (one per line, sorted by id), with `links_external=true` and per-type `link_counts` (D-007).
"""
import json
import re
from collections import Counter
from pathlib import Path

from kb import config
from kb.schema.models import Entity, KnowledgeManifest, Link, dump
from kb.store import files
from kb.store import links as links_mod
from kb.store.layout import KnowledgePaths

MAX_MERGE_HOPS = 10


class NodeNotFound(KeyError):
    pass


class MergeCycle(ValueError):
    pass


# ---------------------------------------------------------------- id → type map (derived)
def read_ids(kp: KnowledgePaths) -> dict[str, str]:
    return json.loads(kp.ids.read_text()) if kp.ids.exists() else {}


def write_ids(kp: KnowledgePaths, ids: dict[str, str]) -> None:
    files.write_json(kp.ids, dict(sorted(ids.items())))


def _sharded(kp: KnowledgePaths, type_: str, manifest: KnowledgeManifest | None) -> bool:
    if manifest is None:
        manifest = files.read_json(kp.manifest, KnowledgeManifest) if kp.manifest.exists() else None
    return bool(manifest and type_ in manifest.sharded_types)


def locate(kp: KnowledgePaths, id_: str, type_: str | None = None,
           manifest: KnowledgeManifest | None = None) -> Path:
    if type_ is None:
        type_ = read_ids(kp).get(id_)
        if type_ is None:  # not in ids.json: either new, or ids.json is stale — check each type folder directly
            for d in sorted(kp.entities.iterdir()) if kp.entities.exists() else []:
                for sharded in (False, True):
                    p = kp.node_path(d.name, id_, sharded)
                    if p.exists():
                        return p
            raise NodeNotFound(id_)
    p = kp.node_path(type_, id_, _sharded(kp, type_, manifest))
    if not p.exists():
        alt = kp.node_path(type_, id_, not _sharded(kp, type_, manifest))
        if alt.exists():
            return alt
        raise NodeNotFound(id_)
    return p


# ---------------------------------------------------------------- read
def _read(path: Path) -> Entity:
    e = Entity.model_validate(files.read_json(path))
    if e.links_external:
        lp = path.with_name(f"{e.id}.links.jsonl")
        e.links = [Link.model_validate(r) for r in files.read_jsonl(lp)]
    return e


def load_node(kp: KnowledgePaths, id_: str, type_: str | None = None, *, follow_merges: bool = True,
              manifest: KnowledgeManifest | None = None) -> Entity:
    e = _read(locate(kp, id_, type_, manifest))
    seen = {e.id}
    hops = 0
    while follow_merges and e.merged_into:
        hops += 1
        if hops > MAX_MERGE_HOPS or e.merged_into in seen:
            raise MergeCycle(f"merge chain from {id_} loops or exceeds {MAX_MERGE_HOPS} hops")
        seen.add(e.merged_into)
        e = _read(locate(kp, e.merged_into, None, manifest))
    return e


def load_nodes(kp: KnowledgePaths, ids: list[str]) -> dict[str, Entity]:
    out = {}
    for i in ids:
        try:
            out[i] = load_node(kp, i)
        except NodeNotFound:
            continue
    return out


def iter_node_paths(kp: KnowledgePaths):
    for p in sorted(kp.entities.glob("*/**/*.json")):
        if not p.name.endswith(".links.jsonl"):
            yield p


# ---------------------------------------------------------------- write
def node_files(kp: KnowledgePaths, e: Entity, manifest: KnowledgeManifest | None = None,
               names_of: dict[str, str] | None = None) -> dict[Path, bytes]:
    """The files that represent `e` on disk: node JSON, and links file when external."""
    inline_max = int(config.get("storage", "inline_links_max", default=2000))
    sharded = _sharded(kp, e.type, manifest)
    path = kp.node_path(e.type, e.id, sharded)
    out: dict[Path, bytes] = {}
    e = trimmed(e)
    links = sorted(e.links, key=lambda l: l.id)
    stored = e.model_copy(update={"links": links})
    if e.links_external or len(links) > inline_max:  # one-way: never moves back inline
        stored = e.model_copy(update={"links": [], "links_external": True,
                                      "link_counts": dict(sorted(Counter(l.type for l in links).items()))})
        out[path.with_name(f"{e.id}.links.jsonl")] = "".join(
            json.dumps(dump(l), sort_keys=True, ensure_ascii=False) + "\n" for l in links).encode()
    out[path] = files.to_json_bytes(stored)
    return out


def trimmed(e: Entity) -> Entity:
    """`e` with its own and its links' sources capped (D-039 item 1)."""
    keep = int(config.get("storage", "provenance_keep_latest", default=10))

    def cap(x):
        provs, dropped = links_mod.trim_provenance(x.provenance, x.provenance_dropped, keep)
        return x if provs is x.provenance else x.model_copy(update={"provenance": provs,
                                                                     "provenance_dropped": dropped})
    new_links = [cap(l) for l in e.links]
    out = cap(e)
    if any(a is not b for a, b in zip(new_links, e.links)):
        out = out.model_copy(update={"links": new_links})
    return out


def save_node(kp: KnowledgePaths, e: Entity, manifest: KnowledgeManifest | None = None,
              names_of: dict[str, str] | None = None) -> list[Path]:
    written = []
    for p, data in node_files(kp, e, manifest, names_of).items():
        files.write_atomic(p, data)
        written.append(p)
    return written


# ---------------------------------------------------------------- readable page (built on request, D-051)
PAGE_LINKS_MAX = 50


def page_links(e: Entity) -> list[Link]:
    """The links a page lists: current ones first, most recent first, at most SIDECAR_LINKS_MAX (D-025)."""
    ordered = sorted(e.links, key=lambda l: (l.valid_to is not None or l.status != "confirmed",
                                             -(l.recorded_at.timestamp()), l.id))
    return ordered[:PAGE_LINKS_MAX]


def _when(l: Link) -> str:
    end = l.valid_to or "present"
    return f"{l.valid_from or '?'} → {end}" + ("  (closed)" if l.valid_to else "")


def vector_text(e: Entity, names_of: dict[str, str] | None = None) -> str:
    """The text embedded for meaning search (plan 1.5): the entry's page, with its facts in a stable order (current
    first, then by kind and other end's name) and no running counts — so a busy entry such as the owner's is not
    embedded again with every message (Phase 13 finding); small entries embed the same content as their page."""
    return render_page(e, names_of, stable=True)


def page(kp: KnowledgePaths, e: Entity) -> str:
    """The entry's readable page, with the names of the entries its facts and encounters point at."""
    ids = {i for l in page_links(e) for i in (l.from_id, l.to_id)} | {s.with_id for s in e.encounter_summary}
    names = {i: x.name for i, x in load_nodes(kp, sorted(ids - {e.id})).items()}
    return render_page(e, names)


def render_page(e: Entity, names_of: dict[str, str] | None = None, stable: bool = False) -> str:
    """Readable Markdown (plan 1.5); `stable` (for `vector_text`) orders facts by kind and name and drops counts."""
    names_of = names_of or {}
    lines = [f"# {e.name} ({e.type})"]
    if e.aliases:
        lines.append("aliases: " + ", ".join(e.aliases))
    if e.tombstone:
        lines.append(f"tombstone: merged into {e.merged_into}" if e.merged_into else "tombstone")
    summary = re.sub(r"; and \d+ more\.$", "; and more.", e.summary or "") if stable else e.summary or ""
    lines += ["", "## Summary", summary, "", "## Attributes"]
    for k, v in sorted({**e.attributes, **e.free_attributes}.items()):
        lines.append(f"- {k}: {v}")
    lines += ["", "## Links"]
    shown = page_links(e) if not stable else sorted(
        e.links, key=lambda l: (l.valid_to is not None or l.status != "confirmed", l.type,
                                names_of.get(l.to_id if l.from_id == e.id else l.from_id, ""), l.id))[:PAGE_LINKS_MAX]
    for l in shown:
        out = l.from_id == e.id
        other_id, other_type = (l.to_id, l.to_type) if out else (l.from_id, l.from_type)
        other = names_of.get(other_id, other_id)
        attrs = ", ".join(f"{k}={v}" for k, v in sorted(l.attributes.items()))
        arrow = f"{l.type} →" if out else f"← {l.type}"
        state = "" if l.status == "confirmed" else f" [{l.status}]"
        lines.append(f"- {arrow} {other} ({other_type})" + (f" [{attrs}]" if attrs else "") + f" {_when(l)}{state}")
    if len(e.links) > len(shown) and stable:
        lines.append("- … and more")
    elif len(e.links) > len(shown):
        counts = Counter(l.type for l in e.links)
        lines.append(f"- … {len(e.links) - len(shown)} more ("
                     + ", ".join(f"{t}: {n}" for t, n in sorted(counts.items())) + ")")
    if e.encounter_summary:
        lines += ["", "## Encounters"]
        for s in e.encounter_summary:
            lines.append(f"- {s.year}: with {names_of.get(s.with_id, s.with_id)}" if stable else
                         f"- {s.year}: {s.count} with {names_of.get(s.with_id, s.with_id)} ({s.first} → {s.last})")
    return "\n".join(lines).rstrip() + "\n"
