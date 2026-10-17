"""Monthly close-out (plan 10.1, D-034 item 5): months older than the hot window (this month and the last) are rolled
up and archived; nothing is deleted.

  1 per-year summaries rebuilt (indexes/summaries) and each person's `encounter_summary` updated for those years
  2 the month's events (every version, in order) compressed into events/YYYY/archive/MM.jsonl.zst — read
    transparently by read_year; a late event for a closed month is folded in the next time the job runs
  3 manifest.closed_months updated; one git commit
Idempotent: a month already closed with no new lines is left alone."""
from datetime import datetime

from kb import timeutil
from kb.schema.models import EncounterSummary, Event
from kb.services.context import ctx, embedder
from kb.store import events as events_mod
from kb.store import files, git, nodes
from kb.store import manifest as manifest_mod
from kb.store.commit import CommitSet, commit

HOT_MONTHS = 2


def _due_months(kp, now: datetime) -> list[tuple[str, str]]:
    hot = {f"{y:04d}/{m:02d}" for y, m in events_mod.hot_months(now, HOT_MONTHS)}
    root = kp.events_root("encounter")
    out = []
    for p in sorted(root.glob("*/*.jsonl")) if root.exists() else []:
        y, mm = p.parent.name, p.stem
        if not y.isdigit():
            continue
        if mm == "00":                                   # year-only dates: closed once the year is over
            if int(y) < now.year:
                out.append((y, mm))
        elif f"{y}/{mm}" not in hot and (int(y), int(mm)) < (now.year, now.month):
            out.append((y, mm))
    return out


def close_months(user_id: str, now: datetime) -> str:
    c = ctx(user_id)
    kp = c.kp
    due = _due_months(kp, now)
    if not due:
        return "nothing to close"
    years = sorted({y for y, _ in due})
    # 1. summaries on the people involved (one knowledge commit through the write path)
    upserts = []
    for y in years:
        events_mod.write_summary(kp, y)
        for eid, lines in events_mod.build_summary(kp, y).items():
            try:
                e = nodes.load_node(kp, eid, follow_merges=False)
            except nodes.NodeNotFound:
                continue
            if e.tombstone:
                continue
            kept = [s for s in e.encounter_summary if s.year != int(y)]
            new = sorted([*kept, *lines], key=lambda s: (s.year, s.with_id, s.context_id or ""))
            if [s.model_dump() for s in new] != [s.model_dump() for s in e.encounter_summary]:
                upserts.append(e.model_copy(update={"encounter_summary": new}))
    if upserts:
        commit(CommitSet(user_id=user_id, reason="job: close months (summaries)", by="job", entities_upsert=upserts),
               embedder=embedder())
    # 2–3. archive the month files
    closed = []
    with files.UserLock(kp.root):
        for y, mm in due:
            src = kp.events_root("encounter") / y / f"{mm}.jsonl"
            arc = kp.events_root("encounter") / y / "archive" / f"{mm}.jsonl.zst"
            rows = files.read_zstd_json(arc) if arc.exists() else []
            rows += list(files.read_jsonl(src))
            for r in rows:
                Event.model_validate(r)                  # never archive something unreadable
            files.write_zstd_json(arc, rows)
            src.unlink()
            closed.append(f"{y}-{mm}")
        m = manifest_mod.load(kp)
        m.closed_months = sorted(set(m.closed_months) | set(closed))
        manifest_mod.save(kp, m)
        git.commit(kp.root, f"job: close months {', '.join(closed)}")
    return f"closed {', '.join(closed)}; {len(upserts)} people's yearly summaries updated"
