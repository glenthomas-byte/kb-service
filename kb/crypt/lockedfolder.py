"""The locked folder (D-060 decision 2 (a)): a memory switched on lives in a folder the operating system locks, so
everything in it (entries, history, messages, search indexes) is locked on disk and works unchanged.

- macOS: an encrypted disk image per memory, <users_root>/<user>.sparsebundle (AES-256, APFS), opened with the
  memory's data key and shown at the memory's usual folder, <users_root>/<user>. Never shown in Finder, never put
  in the keychain.
- Linux (hosted): the disk format's own per-folder encryption (fscrypt). Not built yet: it comes with the Linux test
  round (D-060 step 5), as it cannot be tried on this Mac.

A locked memory is opened on first use (`layout.user_root` calls `open_folder`), which needs the key service; while
it cannot be reached the memory is "locked" and nothing is read or written for it. Folders are closed when the
server stops.

Switching a memory on or off is a one-time move (`switch_on`, `switch_off`): a backup first, everything copied
across and checked file by file, and only then the old copy removed. Do it with the server stopped. It needs
encryption.mode "standard" to switch on; switching off is always allowed."""
import atexit
import hashlib
import os
import platform
import shutil
import subprocess
import threading
from pathlib import Path

from kb import config
from kb.crypt import datakeys
from kb.logging import get_logger
from kb.services.errors import KbError

log = get_logger(__name__)
IMAGE = ".sparsebundle"
_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()


def _lock(user: str) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault(user, threading.Lock())


def folder(user: str) -> Path:
    return config.users_root() / user


def image_path(user: str) -> Path:
    return config.users_root() / f"{user}{IMAGE}"


def is_on(user: str) -> bool:
    return image_path(user).exists()


def is_open(user: str) -> bool:
    return os.path.ismount(folder(user))


def locked_users() -> list[str]:
    root = config.users_root()
    if not root.exists():
        return []
    return sorted(p.name[:-len(IMAGE)] for p in root.glob(f"*{IMAGE}") if not p.name.startswith("."))


# ---------------------------------------------------------------- the operating system's part
def _backend() -> str:
    system = platform.system()
    if system == "Darwin":
        return "disk-image"
    if system == "Linux":
        raise KbError("not_ready", "locked folders on Linux are not built yet",
                      "they come with the Linux test round (D-060 step 5)")
    raise KbError("not_ready", f"locked folders are not available on {system}")


def _hdiutil(*args: str, key: bytes | None = None) -> None:
    try:
        r = subprocess.run(["hdiutil", *args], input=key.hex().encode() if key else None,
                           capture_output=True, timeout=300)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise KbError("internal", f"the disk image tool failed: {type(e).__name__}")
    if r.returncode != 0:
        why = (r.stderr or r.stdout).decode(errors="ignore").strip().splitlines()
        raise KbError("internal", f"hdiutil {args[0]} failed: {why[-1] if why else r.returncode}")


def _create(image: Path, key: bytes, user: str) -> None:
    _hdiutil("create", "-type", "SPARSEBUNDLE", "-fs", "APFS", "-encryption", "AES-256", "-stdinpass",
             "-size", str(config.get("encryption", "image_max_size", default="1t")), "-volname", f"kb-{user}",
             "-quiet", str(image), key=key)


def _attach(image: Path, mount: Path, key: bytes) -> None:
    if mount.exists() and (not mount.is_dir() or any(mount.iterdir())):
        raise KbError("conflict", f"{mount} is in the way of opening the locked memory",
                      "it should be empty or absent while the memory is closed")
    mount.mkdir(parents=True, exist_ok=True)
    _hdiutil("attach", "-stdinpass", "-nobrowse", "-noautoopen", "-owners", "on", "-mountpoint", str(mount),
             str(image), key=key)


def _detach(mount: Path) -> None:
    """Close a locked folder. Never forced: files still open in this process are memory-mapped by the search
    libraries, and pulling the folder away under them crashes the process. Open indexes are let go first and the
    close is retried; if something still holds it, KbError "conflict" and the folder stays open."""
    import gc
    import time
    from kb.content import text_index
    text_index.forget_under(mount)
    for attempt in range(5):
        if not os.path.ismount(mount):
            break
        gc.collect()                                     # let go of index objects nothing refers to any more
        try:
            _hdiutil("detach", str(mount), "-quiet")
        except KbError as e:
            if attempt == 4:
                raise KbError("conflict", f"the locked folder {mount.name} is in use and was not closed", str(e))
            time.sleep(0.5 * (attempt + 1))
    try:
        mount.rmdir()
    except OSError:
        pass


# ---------------------------------------------------------------- opening and closing
def open_folder(user: str) -> None:
    """Open a locked memory at its usual folder, if it is switched on and not already open."""
    if not is_on(user) or is_open(user):
        return
    with _lock(user):
        if is_open(user):
            return
        _backend()
        _attach(image_path(user), folder(user), datakeys.data_key(user))
        log.info("locked memory opened", user=user)


def close(user: str) -> None:
    with _lock(user):
        _detach(folder(user))
    datakeys.forget(user)


def close_all() -> None:
    for user in locked_users():
        if is_open(user):
            try:
                close(user)
            except Exception as e:                   # stopping: close what can be closed
                log.warning("could not close a locked memory", user=user, error=str(e))


atexit.register(close_all)


def state(user: str) -> dict:
    return {"on": is_on(user), "open": is_open(user)}


# ---------------------------------------------------------------- switching on and off
def _digest(root: Path) -> dict[str, str]:
    """Every file under root (relative path → sha256) and every folder (→ ""), without lock files."""
    out: dict[str, str] = {}
    for p in sorted(root.rglob("*")):
        if p.name == ".lock":
            continue
        rel = str(p.relative_to(root))
        if p.is_symlink():
            out[rel] = "link:" + os.readlink(p)
        elif p.is_dir():
            out[rel] = ""
        else:
            h = hashlib.sha256()
            with open(p, "rb") as f:
                for block in iter(lambda: f.read(1 << 20), b""):
                    h.update(block)
            out[rel] = h.hexdigest()
    return out


def _copy(src: Path, dst: Path) -> None:
    shutil.copytree(src, dst, symlinks=True, dirs_exist_ok=True, ignore=shutil.ignore_patterns(".lock"))
    if _digest(src) != _digest(dst):
        raise KbError("internal", "the copy does not match the original; nothing was changed")


def _area_locks(user: str):
    from contextlib import ExitStack
    from kb.store import files
    stack = ExitStack()
    for area in (folder(user) / "knowledge", folder(user) / "content"):
        if area.exists():
            stack.enter_context(files.UserLock(area))
    return stack


def switch_on(user: str) -> str:
    """Move a memory into its locked folder. Returns the recovery key, to show the owner once."""
    if datakeys.mode() != "standard":
        raise KbError("forbidden", "encryption is switched off for this service",
                      "set encryption.mode: standard (only after testing, D-060)")
    if config.content_root() is not None:
        raise KbError("validation", "a memory whose messages live elsewhere (storage.content_root) cannot be "
                                    "switched on yet")
    plain = folder(user)
    if is_on(user):
        raise KbError("conflict", f"memory {user!r} is already switched on")
    if not (plain / "knowledge" / "manifest.json").exists():
        raise KbError("not_found", f"user {user} does not exist")
    _backend()
    from kb.jobs import backup
    backup.backup(user)                                         # a backup first
    if datakeys.has_key(user):                                  # left by an attempt that did not finish
        datakeys.record_path(user).unlink()
    datakeys.forget(user)
    _, recovery = datakeys.create(user)
    key = datakeys.data_key(user)
    root = config.users_root()
    staging, staging_mount = root / f".{user}.locking{IMAGE}", root / f".{user}.locking"
    old = root / f".{user}.plain-old"
    moved = False
    try:
        shutil.rmtree(staging, ignore_errors=True)
        _create(staging, key, user)
        _attach(staging, staging_mount, key)
        with _area_locks(user):                                 # nothing changes while it is copied
            _copy(plain, staging_mount)
            _detach(staging_mount)
            from kb.content import text_index
            text_index.forget_under(plain)
            plain.rename(old)
            moved = True
            staging.rename(image_path(user))
        open_folder(user)
        if not (plain / "knowledge" / "manifest.json").exists():
            raise KbError("internal", "the locked memory did not open after the move")
    except BaseException:
        _detach(staging_mount)
        if is_open(user):
            _detach(plain)
        if image_path(user).exists():
            image_path(user).rename(staging)
        if moved:
            if plain.exists():
                plain.rmdir()
            old.rename(plain)
        shutil.rmtree(staging, ignore_errors=True)
        datakeys.record_path(user).unlink(missing_ok=True)
        datakeys.forget(user)
        raise
    shutil.rmtree(old)
    backup.lock_backups(user)                                   # the backups taken while it was plain, too
    log.info("memory switched on: locked with its own key", user=user)
    return recovery


def prepare_new(user: str) -> str:
    """An empty locked folder for a new memory (a restore of a locked backup): its own data key, image, and the
    folder open at its usual place. Returns the new recovery key."""
    if config.content_root() is not None:
        raise KbError("validation", "a locked memory whose messages live elsewhere (storage.content_root) is not "
                                    "supported yet")
    if is_on(user) or folder(user).exists():
        raise KbError("conflict", f"memory {user!r} already exists")
    _backend()
    datakeys.record_path(user).unlink(missing_ok=True)          # left by an attempt that did not finish
    datakeys.forget(user)
    _, recovery = datakeys.create(user)
    try:
        _create(image_path(user), datakeys.data_key(user), user)
        open_folder(user)
    except BaseException:
        remove(user)
        raise
    return recovery


def switch_off(user: str) -> None:
    """Move a locked memory back to a plain folder, then delete its image and data key."""
    if not is_on(user):
        raise KbError("conflict", f"memory {user!r} is not switched on")
    open_folder(user)
    from kb.jobs import backup
    backup.backup(user)
    root = config.users_root()
    out, image_out = root / f".{user}.unlocking", root / f".{user}.unlocking{IMAGE}"
    shutil.rmtree(out, ignore_errors=True)
    renamed = False
    try:
        with _area_locks(user):
            _copy(folder(user), out)
        close(user)
        image_path(user).rename(image_out)
        renamed = True
        if folder(user).exists():
            folder(user).rmdir()
        out.rename(folder(user))
    except BaseException:
        if renamed and not image_path(user).exists():
            image_out.rename(image_path(user))
        shutil.rmtree(out, ignore_errors=True)
        raise
    shutil.rmtree(image_out)
    datakeys.record_path(user).unlink(missing_ok=True)
    datakeys.forget(user)
    log.info("memory switched off: a plain folder again", user=user)


def remove(user: str) -> None:
    """Delete a locked memory outright (its image and data key): used when a user is removed."""
    if is_open(user):
        close(user)
    shutil.rmtree(image_path(user), ignore_errors=True)
    datakeys.record_path(user).unlink(missing_ok=True)
    datakeys.forget(user)
