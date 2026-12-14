"""Each memory's data key (D-060). The key that locks a memory's files, kept on disk only in locked form:

- once by the key service (`by_service`), which is how the memory opens day to day;
- once by the owner's recovery key (`by_recovery`), shown once when the key is made and never stored, so the memory
  can be opened even if the key service account is lost.

The record sits next to the memory, outside its locked folder (it is needed to open it): <users_root>/<user>.keys.json.
The unlocked data key lives only in working memory, for encryption.key_cache_minutes (default 5) after its last
use, and is forgotten when the server stops. It is never written to disk or logged.

Nothing here switches encryption on: making a key does not lock any files (that is the locked folder, step 2)."""
import atexit
import base64
import hashlib
import secrets
import threading
import time
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from kb import config, timeutil
from kb.crypt import keyservice
from kb.crypt.keyservice import KeyServiceError, open_sealed, seal
from kb.logging import get_logger
from kb.services.errors import KbError
from kb.store import files

log = get_logger(__name__)
MODES = ("off", "standard")                       # "advanced" later (D-060)
RECOVERY_PREFIX = "KBR1"


def mode() -> str:
    """The service-wide setting. Off unless set: nothing is locked while it is off."""
    m = str(config.get("encryption", "mode", default="off") or "off").lower()
    if m not in MODES:
        raise KbError("validation", f"unknown encryption mode {m!r}", f"encryption.mode: one of {', '.join(MODES)}")
    return m


def record_path(user: str) -> Path:
    return config.users_root() / f"{user}.keys.json"


def has_key(user: str) -> bool:
    return record_path(user).exists()


def record(user: str) -> dict:
    try:
        return files.read_json(record_path(user))
    except FileNotFoundError:
        raise KbError("not_found", f"memory {user!r} has no data key", "it has not been switched to encryption")


# ---------------------------------------------------------------- the recovery key
def _recovery_text(raw: bytes) -> str:
    s = base64.b32encode(raw).decode().rstrip("=")
    return "-".join([RECOVERY_PREFIX] + [s[i:i + 4] for i in range(0, len(s), 4)])


def _recovery_raw(text: str) -> bytes:
    s = "".join(text.upper().split()).replace("-", "")
    if s.startswith(RECOVERY_PREFIX):
        s = s[len(RECOVERY_PREFIX):]
    try:
        raw = base64.b32decode(s + "=" * (-len(s) % 8))
    except ValueError:
        raw = b""
    if len(raw) != 32:
        raise KbError("validation", "that is not a recovery key", f"it looks like {RECOVERY_PREFIX}-XXXX-XXXX-…")
    return raw


def _recovery_lock_key(raw: bytes) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=b"kb recovery key v1").derive(raw)


def _fingerprint(raw: bytes) -> str:
    return hashlib.sha256(b"kb recovery fingerprint\0" + raw).hexdigest()[:8]


def _recovery_part(data_key: bytes, user: str) -> tuple[dict, str]:
    raw = secrets.token_bytes(32)
    return ({"fingerprint": _fingerprint(raw), "made_at": timeutil.iso(timeutil.now_utc()),
             **seal(_recovery_lock_key(raw), data_key, user)}, _recovery_text(raw))


# ---------------------------------------------------------------- the key in working memory
class _Cache:
    def __init__(self):
        self._keys: dict[str, tuple[bytes, float]] = {}
        self._lock = threading.Lock()

    def get(self, user: str) -> bytes | None:
        with self._lock:
            hit = self._keys.get(user)
            if hit is None or hit[1] < time.monotonic():
                self._keys.pop(user, None)
                return None
            self._keys[user] = (hit[0], time.monotonic() + _ttl())     # kept while in use
            return hit[0]

    def put(self, user: str, key: bytes) -> None:
        with self._lock:
            self._keys[user] = (key, time.monotonic() + _ttl())

    def forget(self, user: str | None = None) -> None:
        with self._lock:
            if user is None:
                self._keys.clear()
            else:
                self._keys.pop(user, None)

    def holding(self, user: str) -> bool:
        with self._lock:
            hit = self._keys.get(user)
            return hit is not None and hit[1] >= time.monotonic()


def _ttl() -> float:
    return float(config.get("encryption", "key_cache_minutes", default=5)) * 60


_cache = _Cache()
atexit.register(_cache.forget)


def forget(user: str | None = None) -> None:
    """Drop the unlocked key (one memory's, or all) from working memory now."""
    _cache.forget(user)


# ---------------------------------------------------------------- making, opening, recovering
def create(user: str) -> tuple[dict, str]:
    """Make the memory's data key, locked by the key service and by a new recovery key. Returns the record and the
    recovery key, which is shown to the owner once and never stored. Refused when the memory already has one."""
    if has_key(user):
        raise KbError("conflict", f"memory {user!r} already has a data key", "use a new recovery key instead")
    svc = keyservice.service()
    data_key = secrets.token_bytes(32)
    try:
        by_service = svc.lock(data_key, user)
    except KeyServiceError as e:
        raise KbError("locked", f"the key service is unavailable: {e}", "try again when it is reachable")
    by_recovery, recovery = _recovery_part(data_key, user)
    rec = {"version": 1, "user": user, "created_at": timeutil.iso(timeutil.now_utc()),
           "service": svc.name, "by_service": by_service, "by_recovery": by_recovery}
    record_path(user).parent.mkdir(parents=True, exist_ok=True)
    files.write_json(record_path(user), rec)
    _cache.put(user, data_key)
    log.info("data key made", user=user, service=svc.name, key_id=by_service.get("key_id"))
    return rec, recovery


def data_key(user: str) -> bytes:
    """The memory's unlocked data key: from working memory, or unlocked by the key service (one call per few
    minutes). When the key service cannot be reached the memory is locked: KbError "locked", and nothing should be
    written for it until it is back."""
    key = _cache.get(user)
    if key is not None:
        return key
    key = unlock_record(record(user))
    _cache.put(user, key)
    return key


def unlock_record(rec: dict, recovery_key: str | None = None) -> bytes:
    """The data key from a key record (the memory's own, or the copy kept in a backup): through the key service, or
    with the recovery key when one is given. Not kept in working memory."""
    user = rec["user"]
    if recovery_key is not None:
        raw = _recovery_raw(recovery_key)
        if _fingerprint(raw) != rec["by_recovery"]["fingerprint"]:
            raise KbError("validation", "that is not this memory's recovery key")
        try:
            return open_sealed(_recovery_lock_key(raw), rec["by_recovery"], user)
        except InvalidTag:
            raise KbError("validation", "that recovery key does not open this memory")
    svc = keyservice.service()
    if rec["service"] != svc.name:
        raise KbError("locked", f"memory {user!r} is locked by the {rec['service']} key service, "
                                f"but this server uses {svc.name}", "open it with its recovery key")
    try:
        return svc.unlock(rec["by_service"], user)
    except KeyServiceError as e:
        raise KbError("locked", f"memory {user!r} is locked: key service unavailable ({e})",
                      "it opens again when the key service is back, or with its recovery key")


def recover(user: str, recovery_key: str) -> dict:
    """Open the memory with its recovery key, and lock its data key again with the key service in use now (for
    when the old key service, or its main key, is gone). The recovery key stays valid."""
    rec = record(user)
    key = unlock_record(rec, recovery_key)
    svc = keyservice.service()
    try:
        rec["by_service"], rec["service"] = svc.lock(key, user), svc.name
    except KeyServiceError as e:
        raise KbError("locked", f"opened, but the key service is unavailable to lock it again: {e}")
    rec["recovered_at"] = timeutil.iso(timeutil.now_utc())
    files.write_json(record_path(user), rec)
    _cache.put(user, key)
    log.info("memory opened with its recovery key", user=user, service=svc.name)
    return rec


def new_recovery_key(user: str) -> str:
    """Replace the recovery key (the old one stops working). Needs the memory open."""
    key = data_key(user)
    rec = record(user)
    rec["by_recovery"], recovery = _recovery_part(key, user)
    files.write_json(record_path(user), rec)
    log.info("new recovery key", user=user)
    return recovery


def status(user: str) -> dict:
    """For Status: is this memory's key made, held by which service, reachable, open now."""
    m = mode()
    out = {"mode": m, "has_key": has_key(user), "service": None, "testing_only": False, "reachable": None,
           "open_now": _cache.holding(user), "recovery_key_made_at": None, "problem": None}
    try:
        svc = keyservice.service()
    except KbError as e:
        return {**out, "problem": e.message}
    out.update(service=svc.name, testing_only=svc.testing_only)
    if not out["has_key"]:
        return out
    rec = record(user)
    out["recovery_key_made_at"] = rec["by_recovery"]["made_at"]
    if rec["service"] != svc.name:
        return {**out, "reachable": False, "problem": f"locked by the {rec['service']} key service"}
    problem = svc.check()
    return {**out, "reachable": problem is None, "problem": problem}
