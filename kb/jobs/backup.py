"""Backups and restore (plan 10.1, 10.4, D-034 item 1).

  backup         daily    <backups>/<user>/<YYYY-MM-DD>/  knowledge.bundle (git, every commit) · content.tar.zst
                          (messages, archive, feed, manifests, task queue; not the indexes) · backup.json (what to
                          expect after a restore); the last KEEP kept. Taken under both area locks: one consistent moment.
  restore        `kb restore <backup> --as <user>`: bundle cloned, content unpacked, every index rebuilt from truth.
  restore_check  weekly   the newest backup restored into a scratch user, compared with what backup.json recorded,
                          then removed.

A memory switched to encryption (D-060) has locked backups: knowledge.bundle.locked and content.tar.zst.locked, sealed
with the memory's data key (kb.crypt.lockfile), plus keys.json, the memory's key record (its key only in locked form).
They are built inside the memory's locked folder, so nothing of them is ever written unlocked outside it. Restoring
one needs the key service or the memory's recovery key, and makes a new locked memory with a new recovery key.

The backups folder is a setting (`backups.root`, default ./backups), so it can point at a synced location."""
import hashlib
import json
import os
import re
import shutil
import subprocess
import tarfile
from datetime import datetime
from pathlib import Path

import zstandard

from kb import config, timeutil
from kb.content.layout import ContentPaths
from kb.logging import get_logger
from kb.store import files, git, nodes
from kb.store import manifest as manifest_mod
from kb.store.layout import KnowledgePaths, content_dir, remove_user, user_root

KEEP = 14
ROLES = ("knowledge.bundle", "content.tar.zst")
SCRATCH_PREFIX = "restore-check-"
_SKIP = {".lock"}
log = get_logger(__name__)


class BackupError(RuntimeError):
    pass


def backups_root() -> Path:
    r = Path(os.environ.get("KB_BACKUPS_ROOT") or config.get("backups", "root", default="./backups"))
    return r if r.is_absolute() else (config.ROOT / r).resolve()


def list_backups(user_id: str) -> list[Path]:
    d = backups_root() / user_id
    return sorted(p for p in d.iterdir() if p.is_dir() and not p.name.startswith(".")
                  and (p / "backup.json").exists()) if d.exists() else []


def _sources_digest(cp: ContentPaths) -> tuple[int, str]:
    """(number of messages, a digest of their ids and content hashes) — what a restore must give back."""
    latest = {r["id"]: r.get("hash", "") for r in files.read_jsonl(cp.source_index)} \
        if cp.source_index.exists() else {}                          # append-only: a moved message's last line wins
    rows = sorted(latest.items())
    return len(rows), hashlib.sha256(json.dumps(rows).encode()).hexdigest()[:16]


def _tar(user_dir: Path, content: Path, out: Path) -> int:
    """content/ (without its indexes) and tasks/ as a zstd-compressed tar, streamed to disk (Phase 13 finding: built
    in memory, the archive and its compressed copy were held at once). The content area is stored as content/
    wherever it lives (storage.content_root), so a backup restores into either layout."""
    n = 0
    part = out.with_name(out.name + ".part")
    with open(part, "wb") as f, zstandard.ZstdCompressor(level=9).stream_writer(f) as z, \
            tarfile.open(fileobj=z, mode="w|") as t:
        for area, base in (("content", content), ("tasks", user_dir / "tasks")):
            if not base.exists():
                continue
            for p in sorted(base.rglob("*")):
                rel = Path(area) / p.relative_to(base)
                if (area == "content" and rel.parts[1:2] == ("indexes",)) or p.name in _SKIP or ".tmp." in p.name:
                    continue
                t.add(p, arcname=str(rel), recursive=False)
                n += p.is_file()
    os.replace(part, out)
    return n


def _locked_memory(user_id: str) -> bool:
    from kb.crypt import lockedfolder
    return lockedfolder.is_on(user_id)


def _seal(work: Path, dest: Path, user_id: str) -> dict:
    """Lock a backup's two files from `work` into `dest`, with the memory's key record beside them."""
    from kb.crypt import datakeys, lockfile
    key = datakeys.data_key(user_id)
    for role in ROLES:
        lockfile.lock(work / role, dest / f"{role}.locked", key, user_id, role)
    rec = datakeys.record(user_id)
    files.write_json(dest / "keys.json", rec)
    return {"service": rec["service"], "key_id": rec["by_service"].get("key_id"),
            "recovery_fingerprint": rec["by_recovery"]["fingerprint"]}


def lock_backups(user_id: str) -> int:
    """Lock the backups taken while the memory was plain (after it is switched on). Copies already sent elsewhere
    (backups.copy_command) are not reached. Returns how many were locked."""
    n = 0
    for d in list_backups(user_id):
        meta = json.loads((d / "backup.json").read_text())
        if meta.get("locked"):
            continue
        meta["locked"] = _seal(d, d, user_id)
        for role in ROLES:
            (d / role).unlink(missing_ok=True)
        meta["bytes"] = sum(p.stat().st_size for p in d.iterdir() if p.name != "backup.json")
        files.write_json(d / "backup.json", meta)
        n += 1
    return n


def backup(user_id: str, now: datetime | None = None) -> dict:
    now = now or timeutil.now_utc()
    root = user_root(user_id)
    kp, cp = KnowledgePaths(root / "knowledge"), ContentPaths.for_user(user_id)
    day = timeutil.local_date(now).isoformat()
    dest = backups_root() / user_id / day
    tmp = dest.with_name(f".{day}.tmp")
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    locked = _locked_memory(user_id)
    work = root / ".backup-work" if locked else tmp                 # locked: built inside the locked folder
    if locked:
        shutil.rmtree(work, ignore_errors=True)
        work.mkdir()
    with files.UserLock(kp.root), files.UserLock(cp.root):          # nothing changes while it is copied
        sha = git.head(kp.root)
        git._run(kp.root, "bundle", "create", "-q", str(work / "knowledge.bundle"), "--all")
        n_files = _tar(root, cp.root, work / "content.tar.zst")
        n_sources, digest = _sources_digest(cp)
        m = manifest_mod.load(kp)
        meta = {"user_id": user_id, "created_at": timeutil.iso(now), "knowledge_sha": sha,
                "counts": m.counts, "schema_version": m.schema_version, "sources": n_sources,
                "sources_digest": digest, "content_files": n_files,
                "ids": len(nodes.read_ids(kp)), "bytes": 0}
    if locked:
        try:
            meta["locked"] = _seal(work, tmp, user_id)
        finally:
            shutil.rmtree(work, ignore_errors=True)
    meta["bytes"] = sum(p.stat().st_size for p in tmp.iterdir())
    files.write_json(tmp / "backup.json", meta)
    shutil.rmtree(dest, ignore_errors=True)                         # a second run on the same day replaces it
    tmp.rename(dest)
    for old in list_backups(user_id)[:-KEEP]:
        shutil.rmtree(old)
    return {**meta, "path": str(dest), "copy": copy_offsite(dest, user_id, day)}


def copy_offsite(dest: Path, user_id: str, day: str) -> str | None:
    """A copy elsewhere (plan 13.5, D-010): `backups.copy_command` runs after each backup with {dir}, {user} and
    {date} filled in — e.g. `aws s3 sync {dir} s3://my-bucket/kb/{user}/{date}` or `rclone copy {dir}
    remote:kb/{user}/{date}`. None when not set; a failed copy is reported, the local backup stays."""
    import shlex
    import subprocess
    tmpl = config.get("backups", "copy_command", default=None)
    if not tmpl:
        return None
    cmd = tmpl.format(dir=shlex.quote(str(dest)), user=shlex.quote(user_id), date=day)
    r = subprocess.run(cmd, shell=True, capture_output=True, text=True,
                       timeout=int(config.get("backups", "copy_timeout_seconds", default=3600)))
    if r.returncode != 0:
        log.error("backup copy failed", user=user_id, error=(r.stderr or r.stdout).strip()[:500])
        return f"failed: {(r.stderr or r.stdout).strip()[:200]}"
    return "ok"


def restore(backup_dir: str | Path, as_user: str, *, embedder, recovery_key: str | None = None) -> dict:
    """A new user from a backup: knowledge cloned with its history, content unpacked, every index rebuilt.
    A locked backup (D-060) is opened through the key service, or with the memory's recovery key when given, and
    restored into a new locked memory with its own new recovery key (in the result, to show once)."""
    from kb.content.store import load_manifest
    from kb.store.rebuild import rebuild
    src = Path(backup_dir)
    meta = json.loads((src / "backup.json").read_text())
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", as_user):
        raise BackupError(f"invalid user id {as_user!r}: lowercase letters, digits, '-' or '_' (max 64)")
    root = user_root(as_user)
    if root.exists() or content_dir(as_user).exists() or _locked_memory(as_user):
        raise BackupError(f"user {as_user} already exists; restore into a new user id")
    locked, new_recovery = meta.get("locked"), None
    if locked:
        from kb.crypt import datakeys
        rec = json.loads((src / "keys.json").read_text())
        key = datakeys.unlock_record(rec, recovery_key)            # before anything is made
    try:
        if locked:
            from kb.crypt import lockedfolder, lockfile
            new_recovery = lockedfolder.prepare_new(as_user)
            work = root / ".restore-work"                            # unlocked only inside the new locked folder
            work.mkdir()
            for role in ROLES:
                lockfile.unlock(src / f"{role}.locked", work / role, key, rec["user"], role)
        else:
            root.mkdir(parents=True)
            work = src
        r = subprocess.run(["git", "clone", "-q", "-b", "main", str(work / "knowledge.bundle"), str(root / "knowledge")],
                           capture_output=True, text=True)
        if r.returncode != 0:
            raise BackupError(f"git clone: {r.stderr.strip()}")
        git._run(root / "knowledge", "remote", "remove", "origin")
        with open(work / "content.tar.zst", "rb") as f, zstandard.ZstdDecompressor().stream_reader(f) as z, \
                tarfile.open(fileobj=z, mode="r|") as t:                 # streamed, not read into memory
            t.extractall(root, filter="data")
        if locked:
            shutil.rmtree(work)
        kp, cp = KnowledgePaths(root / "knowledge"), ContentPaths.for_user(as_user)
        if cp.root != root / "content":                              # the content area lives elsewhere
            cp.root.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(root / "content", cp.root)
        for d in (kp.entities, kp.events_root("encounter"), kp.events_root("run"), kp.indexes, kp.feed, cp.inbox, cp.staged,
                  cp.archive, cp.indexes, cp.mentions):                 # folders git does not keep when empty
            d.mkdir(parents=True, exist_ok=True)
        for kind in ("proposals", "answers", "tests", "identity_links"):
            kp.record_dir(kind).mkdir(parents=True, exist_ok=True)
        if as_user != meta["user_id"]:
            km = manifest_mod.load(kp)
            km.user_id = as_user
            manifest_mod.save(kp, km)
            cm = load_manifest(cp)
            files.write_json(cp.manifest, cm.model_copy(update={"user_id": as_user}))
            git.commit(kp.root, f"restore: from backup {src.name} of {meta['user_id']} as {as_user}")
        report = rebuild(as_user, embedder=embedder)
    except Exception:
        remove_user(as_user)                                         # never leave a half-restored user
        raise
    return {"user_id": as_user, "from": str(src), "differences": compare(as_user, meta),
            "rebuild": {"entities": report.entities, "sources": report.sources, "invalid": report.invalid},
            "locked": bool(locked), **({"recovery_key": new_recovery} if new_recovery else {})}


def compare(user_id: str, meta: dict) -> list[str]:
    """What differs between a restored user and what its backup recorded (empty = identical)."""
    root = user_root(user_id)
    kp, cp = KnowledgePaths(root / "knowledge"), ContentPaths.for_user(user_id)
    out = []
    head = git.head(kp.root)
    base = meta["knowledge_sha"]
    if base and git._proc(kp.root, "merge-base", "--is-ancestor", base, head or "HEAD").returncode != 0:
        out.append(f"history: the backed-up commit {base} is not in the restored history")
    m = manifest_mod.load(kp)
    if m.counts != meta["counts"]:
        out.append(f"counts: {m.counts} ≠ {meta['counts']}")
    if len(nodes.read_ids(kp)) != meta["ids"]:
        out.append(f"entries: {len(nodes.read_ids(kp))} ≠ {meta['ids']}")
    n, digest = _sources_digest(cp)
    if (n, digest) != (meta["sources"], meta["sources_digest"]):
        out.append(f"messages: {n} ({digest}) ≠ {meta['sources']} ({meta['sources_digest']})")
    return out


def restore_check(user_id: str, now: datetime | None = None, *, embedder=None, recovery_key: str | None = None) -> str:
    """The newest backup restored into a scratch user and compared, then removed. A locked backup (D-060) is opened
    through the key service, or with the recovery key when given (the owner's own drill, `kb encryption drill`)."""
    from kb.services.context import embedder as default_embedder
    found = list_backups(user_id)
    if not found:
        return "no backup yet"
    scratch = f"{SCRATCH_PREFIX}{user_id}"[:64]
    remove_user(scratch)                                             # left by a crash: start clean
    try:
        r = restore(found[-1], scratch, embedder=embedder or default_embedder(), recovery_key=recovery_key)
    finally:
        remove_user(scratch)
    if r["differences"] or r["rebuild"]["invalid"]:
        raise BackupError(f"backup {found[-1].name} does not restore cleanly: "
                          f"{'; '.join(r['differences'] + r['rebuild']['invalid'])[:300]}")
    out = f"backup {found[-1].name} restored and matched ({r['rebuild']['entities']} entries, " \
          f"{r['rebuild']['sources']} messages)"
    if r["locked"]:
        out += f"; locked, opened {'with the recovery key' if recovery_key else 'through the key service'}"
        out += _recovery_note(user_id, found[-1])
    return out


def _recovery_note(user_id: str, backup_dir: Path) -> str:
    """Whether the backup opens with the memory's current recovery key (an older backup may need an older one)."""
    from kb.crypt import datakeys
    meta = json.loads((backup_dir / "backup.json").read_text())
    if not datakeys.has_key(user_id):
        return ""
    now = datakeys.record(user_id)["by_recovery"]["fingerprint"]
    return "; its recovery copy matches the current recovery key" if meta["locked"]["recovery_fingerprint"] == now \
        else "; NOTE: it opens with an earlier recovery key, not the current one"
