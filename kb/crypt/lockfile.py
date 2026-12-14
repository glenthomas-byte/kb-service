"""Locking a single file with a memory's data key (D-060): for backups, which are archive files outside the memory's
locked folder. Streamed in 1 MB pieces, so a large backup is never held in memory at once.

Format: b"KBL1", an 8-byte random nonce prefix, then pieces of [4-byte length][AES-256-GCM sealed piece]. Each piece
is bound to the memory, the file's role (e.g. "content.tar.zst"), its position and whether it is the last, so pieces
cannot be swapped, reordered, cut off or moved to another file or memory."""
import os
import secrets
import struct
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from kb.services.errors import KbError

MAGIC = b"KBL1"
PIECE = 1 << 20


def _aad(bound_to: str, role: str, i: int, last: bool) -> bytes:
    return f"{bound_to}|{role}|{i}|{int(last)}".encode()


def is_locked(path: Path) -> bool:
    try:
        with open(path, "rb") as f:
            return f.read(4) == MAGIC
    except OSError:
        return False


def lock(src: Path, dst: Path, key: bytes, bound_to: str, role: str) -> None:
    aes, prefix = AESGCM(key), secrets.token_bytes(8)
    part = Path(str(dst) + ".part")
    with open(src, "rb") as f, open(part, "wb") as out:
        out.write(MAGIC + prefix)
        piece, i = f.read(PIECE), 0
        while True:
            nxt = f.read(PIECE)
            last = not nxt
            sealed = aes.encrypt(prefix + struct.pack(">I", i), piece, _aad(bound_to, role, i, last))
            out.write(struct.pack(">I", len(sealed)) + sealed)
            if last:
                break
            piece, i = nxt, i + 1
        out.flush()
        os.fsync(out.fileno())
    os.replace(part, dst)


def unlock(src: Path, dst: Path, key: bytes, bound_to: str, role: str) -> None:
    aes = AESGCM(key)
    part = Path(str(dst) + ".part")
    try:
        with open(src, "rb") as f, open(part, "wb") as out:
            head = f.read(12)
            if head[:4] != MAGIC:
                raise KbError("validation", f"{src.name} is not a locked file")
            prefix, i = head[4:], 0
            size = f.read(4)
            while size:
                sealed = f.read(struct.unpack(">I", size)[0])
                size = f.read(4)
                out.write(aes.decrypt(prefix + struct.pack(">I", i), sealed, _aad(bound_to, role, i, not size)))
                i += 1
            if i == 0:
                raise KbError("validation", f"{src.name} is empty")
    except InvalidTag:
        part.unlink(missing_ok=True)
        raise KbError("validation", f"{src.name} does not open with this key (wrong key, or changed or cut short)")
    except BaseException:
        part.unlink(missing_ok=True)
        raise
    os.replace(part, dst)
