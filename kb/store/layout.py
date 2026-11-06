"""Per-user directory layout (plan 1.3, D-019): users/<id>/knowledge/ and users/<id>/content/.

This module owns the knowledge area; kb.content.layout owns the content area.
"""
from dataclasses import dataclass
from pathlib import Path

from kb import config, timeutil

KNOWLEDGE_GITIGNORE = "indexes/\n.lock\n*.tmp.*\n"


def user_root(user_id: str) -> Path:
    return config.users_root() / user_id


def content_dir(user_id: str) -> Path:
    """A user's content area: users/<id>/content, or <storage.content_root>/<id> when that is set."""
    r = config.content_root()
    return r / user_id if r else user_root(user_id) / "content"


def remove_user(user_id: str) -> None:
    """Delete a user's folder and, when it lives elsewhere, their content area."""
    import shutil
    shutil.rmtree(content_dir(user_id), ignore_errors=True)
    shutil.rmtree(user_root(user_id), ignore_errors=True)


@dataclass(frozen=True)
class KnowledgePaths:
    root: Path                                  # users/<id>/knowledge

    @classmethod
    def for_user(cls, user_id: str) -> "KnowledgePaths":
        return cls(user_root(user_id) / "knowledge")

    # truth
    @property
    def manifest(self) -> Path: return self.root / "manifest.json"
    @property
    def schema(self) -> Path: return self.root / "schema.json"
    @property
    def feed(self) -> Path: return self.root / "feed"      # pieces of about 1 MB (kb.store.feed, D-039 item 5)
    @property
    def entities(self) -> Path: return self.root / "entities"

    def type_dir(self, type_: str) -> Path:
        return self.entities / type_

    def node_path(self, type_: str, id_: str, sharded: bool = False) -> Path:
        # shard on the id's LAST two characters: UUIDv7 starts with a timestamp, so prefixes cluster (D-025)
        d = self.type_dir(type_) / id_[-2:] if sharded else self.type_dir(type_)
        return d / f"{id_}.json"

    def sidecar_path(self, type_: str, id_: str, sharded: bool = False) -> Path:
        return self.node_path(type_, id_, sharded).with_suffix(".md")

    def links_path(self, type_: str, id_: str, sharded: bool = False) -> Path:
        return self.node_path(type_, id_, sharded).with_name(f"{id_}.links.jsonl")

    def events_root(self, kind: str = "encounter") -> Path:
        return self.root / ("runs" if kind == "run" else "events")

    def events_partition(self, occurred_on: str, kind: str = "encounter") -> Path:
        """events/YYYY/MM.jsonl by occurred_on; year-only dates go to YYYY/00.jsonl."""
        y, mo = occurred_on[:4], occurred_on[5:7] if len(occurred_on) >= 7 else "00"
        return self.events_root(kind) / y / f"{mo}.jsonl"

    def record_dir(self, kind: str) -> Path:   # proposals | answers | tests | identity_links
        return self.root / kind

    def record_path(self, kind: str, id_: str) -> Path:
        """Where a record is written. Proposals and answers grow by one per message, so they go in 256 groups by the
        id's last two characters (D-039 item 2): a commit rewrites one small folder's listing, not a huge one."""
        d = self.record_dir(kind)
        return d / id_[-2:] / f"{id_}.json" if kind in GROUPED else d / f"{id_}.json"

    def find_record(self, kind: str, id_: str) -> Path:
        """The record's file: in its group, else where it was before the groups (until a rebuild moves it)."""
        p = self.record_path(kind, id_)
        flat = self.record_dir(kind) / f"{id_}.json"
        return flat if not p.exists() and flat.exists() else p

    def record_files(self, kind: str) -> list[Path]:
        d = self.record_dir(kind)
        return sorted([*d.glob("*/*.json"), *d.glob("*.json")]) if kind in GROUPED else sorted(d.glob("*.json"))

    # derived
    @property
    def indexes(self) -> Path: return self.root / "indexes"
    @property
    def names(self) -> Path: return self.indexes / "names"
    @property
    def ids(self) -> Path: return self.indexes / "ids.json"
    @property
    def vectors(self) -> Path: return self.indexes / "vectors"

    def summary_path(self, year: str | int) -> Path:
        return self.indexes / "summaries" / "events" / f"{year}.json"


GROUPED = ("proposals", "answers")


def ungrouped(kp: KnowledgePaths) -> list[Path]:
    """Proposals and answers written before the groups: moved into them by rebuild."""
    return [p for kind in GROUPED for p in sorted(kp.record_dir(kind).glob("*.json"))]


def year_month(ts) -> str:
    return timeutil.to_utc(ts).strftime("%Y-%m")
