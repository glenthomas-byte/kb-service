"""Purge removed messages (plan 13.2, D-038 item 2): 14 days after the owner removed a message — as long as the
backups that still hold it are kept — its text, passages, pointers and mentions are cut from content/removed/,
leaving id, hash, channel and dates so it is still recognised and not imported again."""
from datetime import datetime, timedelta

from kb import timeutil
from kb.services.context import ctx
from kb.store import files

AFTER = timedelta(days=14)


def purge_removed(user_id: str, now: datetime | None = None) -> int:
    from kb.content import sources as src_mod
    c = ctx(user_id)
    now = now or timeutil.now_utc()
    n = 0
    with files.UserLock(c.cp.root):
        for p, s in list(src_mod.iter_removed(c.cp)):
            if s.text and timeutil.to_utc(s.removed_at) <= now - AFTER:
                files.write_zstd_json(p, s.model_copy(update={"text": "", "chunks": [], "content_pointers": [],
                                                              "mentions": [], "participants": [], "author": None,
                                                              "classification": None}))
                n += 1
    return n
