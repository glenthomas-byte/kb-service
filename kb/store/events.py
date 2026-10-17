"""Events and runs (plan 1.6): monthly JSON-lines partitions by occurred_on. One implementation, two folders:
kind="encounter" → knowledge/events/, kind="run" → knowledge/runs/."""
from collections import defaultdict
from datetime import datetime
from pathlib import Path

from kb import timeutil
from kb.schema.models import EncounterSummary, Event
from kb.store import files
from kb.store.layout import KnowledgePaths


def partition(kp: KnowledgePaths, ev: Event) -> Path:
    return kp.events_partition(ev.occurred_on, ev.kind)


def append_events(kp: KnowledgePaths, events: list[Event]) -> list[Path]:
    by_path: dict[Path, list[Event]] = defaultdict(list)
    for ev in events:
        by_path[partition(kp, ev)].append(ev)
    for p, evs in by_path.items():
        files.append_jsonl_many(p, evs)
    return list(by_path)


def latest(evs: list[Event]) -> list[Event]:
    """Events are append-only: a later line with the same id is a newer version (a plan that happened, a
    cancellation, an undo). Keep the latest per id; hide withdrawn ones."""
    by_id: dict[str, Event] = {}
    for ev in evs:
        by_id[ev.id] = ev
    return [ev for ev in by_id.values() if ev.status != "withdrawn"]


def read_month(kp: KnowledgePaths, year: int, month: int, kind: str = "encounter") -> list[Event]:
    p = kp.events_root(kind) / f"{year:04d}" / f"{month:02d}.jsonl"
    return latest([Event.model_validate(r) for r in files.read_jsonl(p)])


def hot_months(now: datetime, window: int = 2) -> list[tuple[int, int]]:
    y, m = now.year, now.month
    out = []
    for _ in range(window):
        out.append((y, m))
        y, m = (y - 1, 12) if m == 1 else (y, m - 1)
    return out


def read_hot(kp: KnowledgePaths, window: int = 2, kind: str = "encounter") -> list[Event]:
    return [ev for y, m in hot_months(timeutil.now_utc(), window) for ev in read_month(kp, y, m, kind)]


def years(kp: KnowledgePaths, kind: str = "encounter") -> list[str]:
    root = kp.events_root(kind)
    return sorted(p.name for p in root.iterdir() if p.is_dir() and p.name.isdigit()) if root.exists() else []


def read_year(kp: KnowledgePaths, year: str, kind: str = "encounter") -> list[Event]:
    """All events of a year: monthly files plus closed months under archive/ (zstd JSON lists)."""
    root = kp.events_root(kind) / year
    out: list[Event] = []
    for p in sorted(root.glob("*.jsonl")):
        out += [Event.model_validate(r) for r in files.read_jsonl(p)]
    for p in sorted((root / "archive").glob("*.jsonl.zst")) if (root / "archive").exists() else []:
        out += [Event.model_validate(r) for r in files.read_zstd_json(p)]
    return latest(out)


def count(kp: KnowledgePaths, kind: str = "encounter") -> int:
    return sum(len(read_year(kp, y, kind)) for y in years(kp, kind))


def build_summary(kp: KnowledgePaths, year: str) -> dict[str, list[EncounterSummary]]:
    """Encounter roll-up per participant for one year (derived): participant → one line per (other, context)."""
    acc: dict[tuple[str, str, str | None], dict] = {}
    canon_cache: dict[str, str] = {}

    def canon(i: str) -> str:                          # an entry merged away counts for the one it was merged into
        if i not in canon_cache:
            from kb.store import nodes
            try:
                canon_cache[i] = nodes.load_node(kp, i).id
            except Exception:
                canon_cache[i] = i
        return canon_cache[i]

    for ev in read_year(kp, year, "encounter"):
        if ev.status != "happened":                    # plans and cancellations are not encounters (D-033)
            continue
        people = list(dict.fromkeys(canon(p) for p in ev.participants))
        ctx_id = canon(ev.context_id) if ev.context_id else None
        for a in people:
            for b in people:
                if a == b:
                    continue
                k = (a, b, ctx_id)
                s = acc.setdefault(k, {"count": 0, "first": ev.occurred_on, "last": ev.occurred_on, "src": []})
                s["count"] += 1
                if timeutil.sort_key(ev.occurred_on) < timeutil.sort_key(s["first"]):
                    s["first"] = ev.occurred_on
                if timeutil.sort_key(ev.occurred_on) > timeutil.sort_key(s["last"]):
                    s["last"] = ev.occurred_on
                if len(s["src"]) < 50 and ev.provenance.source_id not in s["src"]:
                    s["src"].append(ev.provenance.source_id)
    out: dict[str, list[EncounterSummary]] = defaultdict(list)
    for (a, b, ctx), s in sorted(acc.items(), key=lambda kv: (kv[0][0], kv[0][1], kv[0][2] or "")):
        out[a].append(EncounterSummary(with_id=b, context_id=ctx, year=int(year), count=s["count"],
                                       first=s["first"], last=s["last"], source_ids=sorted(s["src"])))
    return dict(out)


def write_summary(kp: KnowledgePaths, year: str) -> None:
    summary = build_summary(kp, year)
    files.write_json(kp.summary_path(year), {k: [s.model_dump(mode="json", exclude_none=True) for s in v]
                                             for k, v in sorted(summary.items())})


def read_summary(kp: KnowledgePaths, year: str) -> dict[str, list[EncounterSummary]]:
    p = kp.summary_path(year)
    if not p.exists():
        return {}
    return {k: [EncounterSummary.model_validate(s) for s in v] for k, v in files.read_json(p).items()}
