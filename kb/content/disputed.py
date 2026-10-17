"""Disputed messages (D-032 item 2): a message one of whose facts the owner corrected as never true. The archive is
never rewritten, so the marks live beside it: content/disputed.jsonl (truth, append-only) — one line per mark or
unmark {source_id, link_id, by (correction id), active, at}. The latest line per (source, correction) wins."""
from kb import timeutil
from kb.content.layout import ContentPaths
from kb.store import files


def _path(cp: ContentPaths):
    return cp.root / "disputed.jsonl"


def mark(cp: ContentPaths, source_ids: list[str], link_id: str, by: str, active: bool = True) -> None:
    now = timeutil.iso(timeutil.now_utc())
    files.append_jsonl_many(_path(cp), [{"source_id": s, "link_id": link_id, "by": by, "active": active, "at": now}
                                        for s in source_ids])


def unmark_by(cp: ContentPaths, correction_id: str) -> int:
    rows = [r for r in current(cp).values() if r["by"] == correction_id]
    if rows:
        files.append_jsonl_many(_path(cp), [{**r, "active": False, "at": timeutil.iso(timeutil.now_utc())}
                                            for r in rows])
    return len(rows)


def current(cp: ContentPaths) -> dict[tuple[str, str], dict]:
    out = {}
    for r in files.read_jsonl(_path(cp)):
        if r["active"]:
            out[(r["source_id"], r["by"])] = r
        else:
            out.pop((r["source_id"], r["by"]), None)
    return out


def sources(cp: ContentPaths) -> set[str]:
    """Messages that currently have a fact the owner said was never true."""
    return {s for s, _ in current(cp)}
