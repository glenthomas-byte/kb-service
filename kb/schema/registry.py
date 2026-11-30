"""Schema registry (plan 1.2): base schema + per-user extension, merged; validation of entities and links.

The extension (`knowledge/schema.json`) may add entity types, link types, attributes and synonyms, and widen a
relation to more kinds of entry (`link_endpoints`, Phase 10); it may never remove or redefine base definitions,
and may not touch the reserved `unclassified` type.
"""
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from kb.schema.models import Entity, Link

BASE_PATH = Path(__file__).with_name("base_schema.json")
BUSINESS_TYPES = {"table", "column", "metric", "business_rule", "process", "step", "document"}   # work knowledge
ATTRIBUTE_TYPES = {"string", "integer", "number", "boolean", "partial_date", "timestamp", "id", "json", "list[string]"}
_PARTIAL = re.compile(r"^\d{4}(-\d{2}(-\d{2})?)?$")
_ID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


class SchemaError(ValueError):
    pass


@dataclass
class Schema:
    version: str
    entity_types: dict[str, dict] = field(default_factory=dict)
    link_types: dict[str, dict] = field(default_factory=dict)
    synonyms: dict[str, dict[str, str]] = field(default_factory=lambda: {"entity_types": {}, "link_types": {},
                                                                        "event_kinds": {}, "attributes": {}})
    event_kinds: dict[str, dict] = field(default_factory=dict)              # Phase 7 (D-033)
    base_version: str | None = None           # extensions only
    link_endpoints: dict[str, dict[str, list[str]]] = field(default_factory=dict)   # extensions only: widenings

    @classmethod
    def from_dict(cls, d: dict) -> "Schema":
        syn = d.get("synonyms") or {}
        return cls(version=str(d.get("version", "0")), entity_types=dict(d.get("entity_types") or {}),
                   link_types=dict(d.get("link_types") or {}),
                   synonyms={"entity_types": dict(syn.get("entity_types") or {}),
                             "link_types": dict(syn.get("link_types") or {}),
                             "event_kinds": dict(syn.get("event_kinds") or {}),
                             "attributes": dict(syn.get("attributes") or {})},
                   event_kinds=dict(d.get("event_kinds") or {}), base_version=d.get("base_version"),
                   link_endpoints={k: {s: list(v.get(s) or []) for s in ("from", "to")}
                                   for k, v in (d.get("link_endpoints") or {}).items()})

    def to_dict(self) -> dict:
        out = {"version": self.version, "entity_types": self.entity_types, "link_types": self.link_types,
               "synonyms": self.synonyms, **({"event_kinds": self.event_kinds} if self.event_kinds else {})}
        if self.base_version is not None:
            out["base_version"] = self.base_version
        if self.link_endpoints:
            out["link_endpoints"] = self.link_endpoints
        return out


@dataclass
class MergedSchema(Schema):
    ext_version: str = "0"
    type_parents: dict[str, str] = field(default_factory=dict)   # Phase 14 priors: school → organization …

    @property
    def schema_version(self) -> str:
        return f"{self.version}+{self.ext_version}"


def load_base() -> Schema:
    return Schema.from_dict(json.loads(BASE_PATH.read_text()))


def load_user(knowledge_dir: Path) -> Schema:
    p = Path(knowledge_dir) / "schema.json"
    if not p.exists():
        return Schema(version="0", base_version=load_base().version)
    return Schema.from_dict(json.loads(p.read_text()))


def merge(base: Schema, ext: Schema) -> MergedSchema:
    m = MergedSchema(version=base.version, entity_types=json.loads(json.dumps(base.entity_types)),
                     link_types=json.loads(json.dumps(base.link_types)),
                     synonyms=json.loads(json.dumps(base.synonyms)), ext_version=ext.version,
                     event_kinds=json.loads(json.dumps(base.event_kinds)))
    m.synonyms.setdefault("event_kinds", {})
    for name, d in ext.event_kinds.items():
        if m.event_kinds.get(name, {}).get("reserved"):
            raise SchemaError(f"the reserved event kind {name!r} cannot be redefined")
        m.event_kinds[name] = {"description": (d or {}).get("description", "")}
    for name, d in ext.entity_types.items():
        if name == "unclassified":
            raise SchemaError("the reserved type 'unclassified' cannot be redefined by an extension")
        if name in m.entity_types:
            base_attrs = m.entity_types[name].get("attributes", {})
            for a, t in (d.get("attributes") or {}).items():
                if a in base_attrs and base_attrs[a] != t:
                    raise SchemaError(f"extension changes the type of {name}.{a}")
                base_attrs[a] = _check_attr_type(t, f"{name}.{a}")
            m.entity_types[name]["attributes"] = base_attrs
        else:
            m.entity_types[name] = {"description": str(d.get("description") or ""),
                                    "attributes": {a: _check_attr_type(t, f"{name}.{a}")
                                                   for a, t in (d.get("attributes") or {}).items()}}
    for name, d in ext.link_types.items():
        if name in m.link_types:          # the same name in the base (e.g. added there later): the owner's kinds of
            for end in ("from", "to"):    # entry are kept as a widening; the base's are never removed
                have = m.link_types[name][end]
                if "*" not in have:
                    m.link_types[name][end] = [*have, *(t for t in d.get(end, []) if t not in have)]
            for a, t in (d.get("attributes") or {}).items():
                m.link_types[name].setdefault("attributes", {})[a] = _check_attr_type(t, f"{name}.{a}")
        else:
            m.link_types[name] = {"from": list(d["from"]), "to": list(d["to"]),
                                  "attributes": {a: _check_attr_type(t, f"{name}.{a}")
                                                 for a, t in (d.get("attributes") or {}).items()}}
    for name, sides in ext.link_endpoints.items():   # widenings: a relation may link more kinds of entry
        if name not in m.link_types:
            raise SchemaError(f"widening an unknown link type {name!r}")
        for end in ("from", "to"):
            have = m.link_types[name][end]
            for t in sides.get(end, []):
                if t == "unclassified":
                    raise SchemaError("a relation cannot be widened to 'unclassified'")
                if "*" not in have and t not in have:
                    m.link_types[name][end] = have = [*have, t]
    for kind in ("entity_types", "link_types", "event_kinds", "attributes"):
        m.synonyms.setdefault(kind, {}).update(ext.synonyms.get(kind, {}))
    for name, d in m.link_types.items():          # endpoints must be existing types (or "*")
        for end in ("from", "to"):
            unknown = [t for t in d[end] if t != "*" and t not in m.entity_types]
            if unknown:
                raise SchemaError(f"link type {name}: unknown {end} type(s) {', '.join(unknown)}")
    return m


def load_merged(knowledge_dir: Path) -> MergedSchema:
    m = merge(load_base(), load_user(knowledge_dir))
    from kb.schema import priors
    from kb.store.layout import KnowledgePaths
    m.type_parents = priors.type_parents(KnowledgePaths(Path(knowledge_dir)))
    return m


def ancestors(t: str, schema: "MergedSchema") -> list[str]:
    out, seen = [], {t}
    while (t := getattr(schema, "type_parents", {}).get(t)) and t not in seen:
        out.append(t)
        seen.add(t)
    return out


def _check_attr_type(t: str, where: str) -> str:
    if t not in ATTRIBUTE_TYPES:
        raise SchemaError(f"{where}: unknown attribute type {t!r}")
    return t


def normalize_type(name: str, schema: Schema, kind: str = "entity_types") -> str:
    n = name.strip().lower().replace(" ", "_")
    return schema.synonyms.get(kind, {}).get(n, n)


def _coerce(value: Any, t: str, where: str) -> Any:
    try:
        if t == "string":
            return str(value)
        if t == "integer":
            if isinstance(value, bool):
                raise ValueError
            return int(value)
        if t == "number":
            return float(value)
        if t == "boolean":
            if isinstance(value, bool):
                return value
            if str(value).lower() in ("true", "yes", "1"):
                return True
            if str(value).lower() in ("false", "no", "0"):
                return False
            raise ValueError
        if t == "partial_date":
            if not _PARTIAL.match(str(value)):
                raise ValueError
            return str(value)
        if t == "id":
            if not _ID.match(str(value)):
                raise ValueError
            return str(value)
        if t == "list[string]":
            if not isinstance(value, list):
                raise ValueError
            return [str(x) for x in value]
        return value  # timestamp, json: stored as given
    except (TypeError, ValueError):
        raise SchemaError(f"{where}: {value!r} is not a valid {t}") from None


def validate_entity(e: Entity, schema: MergedSchema) -> tuple[Entity, list[str]]:
    """Type must exist; typed attributes are coerced; unknown keys move to free_attributes (tier 2).
    Returns (entity, warnings). Raises SchemaError."""
    warnings: list[str] = []
    if e.type not in schema.entity_types:
        raise SchemaError(f"entity {e.id}: unknown type {e.type!r}")
    typed = schema.entity_types[e.type].get("attributes", {})
    attrs, free = {}, dict(e.free_attributes)
    syn = schema.synonyms.get("attributes", {})
    for k, v in e.attributes.items():
        k = syn.get(f"{e.type}.{k}", k)                 # a renamed detail (Phase 10)
        if k in typed:
            attrs[k] = _coerce(v, typed[k], f"{e.type}.{k}")
        else:
            free[k] = v
            warnings.append(f"{e.type}.{k} is not in the schema; moved to free_attributes")
    out = e.model_copy(update={"attributes": attrs, "free_attributes": free})
    return out, warnings


def validate_link(link: Link, schema: MergedSchema) -> Link:
    if link.type not in schema.link_types:
        raise SchemaError(f"link {link.id}: unknown link type {link.type!r}")
    d = schema.link_types[link.type]
    for end, t in (("from", link.from_type), ("to", link.to_type)):
        allowed = d[end]
        if t == "unclassified":
            if "*" not in allowed:
                raise SchemaError(f"link {link.id}: 'unclassified' may only be an endpoint of '*' link types")
        elif t not in schema.entity_types:
            raise SchemaError(f"link {link.id}: unknown {end} type {t!r}")
        elif "*" not in allowed and t not in allowed and not set(ancestors(t, schema)) & set(allowed):
            raise SchemaError(f"link {link.id}: {link.type} does not allow {t!r} as its {end} end")
    typed = d.get("attributes", {})
    attrs = {k: (_coerce(v, typed[k], f"{link.type}.{k}") if k in typed else v) for k, v in link.attributes.items()}
    return link.model_copy(update={"attributes": attrs})


def render(schema: MergedSchema) -> str:
    """Schema as prompt text (used from Phase 4)."""
    lines = ["Entity types:"]
    for name, d in schema.entity_types.items():
        attrs = ", ".join(f"{a}:{t}" for a, t in (d.get("attributes") or {}).items())
        lines.append(f"- {name}" + (f" ({attrs})" if attrs else ""))
    lines.append("\nLink types (from -> to):")
    for name, d in schema.link_types.items():
        attrs = ", ".join(f"{a}:{t}" for a, t in (d.get("attributes") or {}).items())
        desc = f" — {d['description']}" if d.get("description") else ""
        lines.append(f"- {name}: {'|'.join(d['from'])} -> {'|'.join(d['to'])}" + (f" [{attrs}]" if attrs else "") + desc)
    return "\n".join(lines)


def event_kind(name: str, schema: "Schema") -> str | None:
    """The approved event kind for a name (synonyms applied), or None (Phase 7, D-033 item 4)."""
    n = normalize_type(name, schema, "event_kinds")
    return n if n in schema.event_kinds and not schema.event_kinds[n].get("reserved") else None
