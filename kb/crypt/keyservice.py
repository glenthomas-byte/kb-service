"""The key service (D-060): a guarded "lock / unlock" counter for small keys. The main key never leaves it.

- `local-file`: a main key in a local file, for trying it here. Testing only, and Status says so.
- `aws-kms`, `gcp-kms`: the cloud key services, adapters written when the memory is hosted (D-060 build step 5).

Every lock is bound to the memory it belongs to (`bound_to`, the user id): a locked key copied to another memory
does not unlock there.

Settings: encryption.key_service (default local-file); encryption.key_file or KB_KEY_FILE (default
deployment/keyservice.key, git-ignored)."""
import base64
import json
import os
import secrets
from pathlib import Path
from typing import Protocol

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from kb import config, timeutil
from kb.services.errors import KbError


class KeyServiceError(Exception):
    """The key service could not be reached or refused (as opposed to a locked key that is simply wrong)."""


class KeyService(Protocol):
    name: str
    testing_only: bool

    def key_id(self) -> str: ...
    def lock(self, key: bytes, bound_to: str) -> dict: ...
    def unlock(self, locked: dict, bound_to: str) -> bytes: ...
    def check(self) -> str | None: ...           # None when reachable and usable, otherwise why not


def b64(b: bytes) -> str:
    return base64.b64encode(b).decode()


def unb64(s: str) -> bytes:
    return base64.b64decode(s.encode())


def seal(key: bytes, plain: bytes, bound_to: str) -> dict:
    nonce = secrets.token_bytes(12)
    return {"nonce": b64(nonce), "blob": b64(AESGCM(key).encrypt(nonce, plain, bound_to.encode()))}


def open_sealed(key: bytes, sealed: dict, bound_to: str) -> bytes:
    return AESGCM(key).decrypt(unb64(sealed["nonce"]), unb64(sealed["blob"]), bound_to.encode())


class LocalKeyFile:
    """A main key in a file (mode 600), made on first use. For testing only: whoever can read the file can unlock
    every memory, which is exactly what a real key service prevents."""
    name = "local-file"
    testing_only = True

    def __init__(self, path: Path):
        self.path = path

    def _load(self, create: bool) -> dict:
        try:
            return json.loads(self.path.read_text())
        except FileNotFoundError:
            if not create:
                raise KeyServiceError(f"the key file {self.path} does not exist")
        except (OSError, ValueError) as e:
            raise KeyServiceError(f"the key file {self.path} cannot be read: {type(e).__name__}")
        rec = {"key_id": f"local-{secrets.token_hex(4)}", "key": b64(secrets.token_bytes(32)),
               "created_at": timeutil.iso(timeutil.now_utc())}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(rec, f)
        return rec

    def key_id(self) -> str:
        return self._load(create=True)["key_id"]

    def lock(self, key: bytes, bound_to: str) -> dict:
        rec = self._load(create=True)
        return {"key_id": rec["key_id"], **seal(unb64(rec["key"]), key, bound_to)}

    def unlock(self, locked: dict, bound_to: str) -> bytes:
        rec = self._load(create=False)
        if locked.get("key_id") != rec["key_id"]:
            raise KeyServiceError(f"locked by main key {locked.get('key_id')}, but the key file holds {rec['key_id']}")
        try:
            return open_sealed(unb64(rec["key"]), locked, bound_to)
        except InvalidTag:
            raise KeyServiceError("the key service refused: this locked key is not for this memory")

    def check(self) -> str | None:
        try:
            self._load(create=False)
            return None
        except KeyServiceError as e:
            return str(e)


def key_file() -> Path:
    p = Path(os.environ.get("KB_KEY_FILE") or config.get("encryption", "key_file",
                                                          default="deployment/keyservice.key"))
    return p if p.is_absolute() else config.ROOT / p


def service() -> KeyService:
    kind = config.get("encryption", "key_service", default="local-file")
    if kind == "local-file":
        return LocalKeyFile(key_file())
    if kind in ("aws-kms", "gcp-kms"):
        raise KbError("not_ready", f"the {kind} key service is not built yet",
                      "it comes when the memory is hosted (D-060 step 5); use local-file for testing")
    raise KbError("validation", f"unknown key service {kind!r}", "encryption.key_service: local-file")
