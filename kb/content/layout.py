"""Content area layout (D-019): users/<id>/content/ — raw messages, append-only, outside git."""
from dataclasses import dataclass
from pathlib import Path

from kb import timeutil
from kb.schema.models import Source
from kb.store.layout import content_dir


@dataclass(frozen=True)
class ContentPaths:
    root: Path                                  # users/<id>/content, or <storage.content_root>/<id>

    @classmethod
    def for_user(cls, user_id: str) -> "ContentPaths":
        return cls(content_dir(user_id))

    @property
    def manifest(self) -> Path: return self.root / "manifest.json"
    @property
    def feed(self) -> Path: return self.root / "feed.jsonl"
    @property
    def inbox(self) -> Path: return self.root / "inbox"
    @property
    def staged(self) -> Path: return self.root / "staged"
    @property
    def archive(self) -> Path: return self.root / "archive"
    @property
    def indexes(self) -> Path: return self.root / "indexes"
    @property
    def source_index(self) -> Path: return self.indexes / "source_index.jsonl"
    @property
    def vectors(self) -> Path: return self.indexes / "vectors"
    @property
    def chunk_vectors(self) -> Path: return self.vectors / "chunks"
    @property
    def hot_vectors(self) -> Path: return self.vectors / "hot"
    @property
    def mentions(self) -> Path: return self.indexes / "mentions"
    @property
    def text_index(self) -> Path: return self.indexes / "text"

    @property
    def removed(self) -> Path: return self.root / "removed"

    def tier_path(self, s: Source) -> Path:
        """Where a source lives for its current tier (a removed one: removed/, Phase 13)."""
        if s.removed_at is not None:
            return self.removed / f"{s.id}.json.zst"
        if s.tier == "inbox":
            return self.inbox / f"{s.id}.json"
        if s.tier == "staged":
            return self.staged / f"{s.id}.json"
        ym = month_of(s)
        folder = "noise" if s.noise else _safe_channel(s.channel)
        return self.archive / ym[:4] / ym[5:7] / folder / f"{s.id}.json.zst"

    def rel(self, p: Path) -> str:
        return str(Path(p).relative_to(self.root))


def month_of(s: Source) -> str:
    """"YYYY-MM" a source is filed under: the month it is about if known, else the month it arrived."""
    return s.reference_time[:7] if s.reference_time and len(s.reference_time) >= 7 else \
        timeutil.to_utc(s.received_at).strftime("%Y-%m")


def year_of(s: Source) -> int:
    """The passage-vector table a source's passages go in (same rule as its archive folder)."""
    return int(month_of(s)[:4])


def _safe_channel(channel: str) -> str:
    """'import:contacts' → 'import-contacts'; folder-safe."""
    return "".join(c if c.isalnum() or c in "-_" else "-" for c in channel.lower()) or "unknown"
