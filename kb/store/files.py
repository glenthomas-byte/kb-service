"""File primitives (plan 1.4): atomic whole-file writes, append-only JSON lines, zstd JSON, per-area lock.

Stage-then-swap (plan 1.12): `StagedWrites` writes every temp file first, then runs all `os.replace` calls in a
tight loop, so a failure before the swap leaves the originals untouched.
"""
import errno
import fcntl
import json
import os
import time
from pathlib import Path
from typing import Any, Iterator

import zstandard
from pydantic import BaseModel

from kb.schema.models import dump


class LockTimeout(TimeoutError):
    pass


def _tmp_path(path: Path) -> Path:
    return path.with_name(f"{path.name}.tmp.{os.getpid()}")


def _fsync_dir(d: Path) -> None:
    try:
        fd = os.open(d, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _write_tmp(path: Path, data: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = _tmp_path(path)
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    return tmp


def write_atomic(path: Path, data: bytes) -> None:
    tmp = _write_tmp(Path(path), data)
    os.replace(tmp, path)
    _fsync_dir(Path(path).parent)


def to_json_bytes(obj: BaseModel | dict | list) -> bytes:
    if isinstance(obj, BaseModel):
        obj = dump(obj)
    return (json.dumps(obj, sort_keys=True, indent=2, ensure_ascii=False) + "\n").encode()


def write_json(path: Path, obj: BaseModel | dict | list) -> None:
    write_atomic(Path(path), to_json_bytes(obj))


def read_json(path: Path, model_cls: type[BaseModel] | None = None) -> Any:
    data = json.loads(Path(path).read_text())
    return model_cls.model_validate(data) if model_cls else data


def append_jsonl(path: Path, obj: BaseModel | dict) -> None:
    append_jsonl_many(path, [obj])


def append_jsonl_many(path: Path, objs: list[BaseModel | dict]) -> None:
    if not objs:
        return
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = "".join(json.dumps(dump(o) if isinstance(o, BaseModel) else o, sort_keys=True, ensure_ascii=False) + "\n"
                    for o in objs).encode()
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
    try:
        os.write(fd, lines)
        os.fsync(fd)
    finally:
        os.close(fd)


def read_jsonl(path: Path) -> Iterator[dict]:
    path = Path(path)
    if not path.exists():
        return
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    yield json.loads(line)
                except json.JSONDecodeError:
                    continue  # a torn last line from a crash is ignored


def last_jsonl(path: Path) -> dict | None:
    """The last complete line of a JSON-lines file, read from the end (O(1) for large files)."""
    path = Path(path)
    if not path.exists() or path.stat().st_size == 0:
        return None
    with open(path, "rb") as f:
        f.seek(0, os.SEEK_END)
        end = f.tell()
        block, data = 4096, b""
        while end > 0:
            start = max(0, end - block)
            f.seek(start)
            data = f.read(end - start) + data
            end = start
            lines = [ln for ln in data.split(b"\n") if ln.strip()]
            if len(lines) >= 2 or start == 0:
                for ln in reversed(lines):
                    try:
                        return json.loads(ln)
                    except json.JSONDecodeError:
                        continue
                return None
    return None


_ZSTD_LEVEL = 9


def zstd_bytes(obj: BaseModel | dict, level: int = _ZSTD_LEVEL) -> bytes:
    return zstandard.ZstdCompressor(level=level).compress(to_json_bytes(obj))


def write_zstd_json(path: Path, obj: BaseModel | dict, level: int = _ZSTD_LEVEL) -> None:
    write_atomic(Path(path), zstd_bytes(obj, level))


def read_zstd_json(path: Path) -> Any:
    return json.loads(zstandard.ZstdDecompressor().decompress(Path(path).read_bytes()))


def move_atomic(src: Path, dst: Path) -> None:
    Path(dst).parent.mkdir(parents=True, exist_ok=True)
    try:
        os.replace(src, dst)
    except OSError as e:
        if e.errno == errno.EXDEV:
            raise OSError(f"move_atomic: {src} and {dst} are on different filesystems") from e
        raise
    _fsync_dir(Path(dst).parent)


class UserLock:
    """Exclusive lock on <area>/.lock for the duration of a commit. Readers do not lock."""

    def __init__(self, area_dir: Path, timeout: float = 30.0):
        self.path = Path(area_dir) / ".lock"
        self.timeout = timeout
        self._fd: int | None = None

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o644)
        deadline = time.monotonic() + self.timeout
        while True:
            try:
                fcntl.flock(self._fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return self
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    os.close(self._fd)
                    self._fd = None
                    raise LockTimeout(f"could not lock {self.path} within {self.timeout}s")
                time.sleep(0.05)

    def __exit__(self, *exc):
        if self._fd is not None:
            fcntl.flock(self._fd, fcntl.LOCK_UN)
            os.close(self._fd)
            self._fd = None
        return False


class StagedWrites:
    """Collect whole-file writes, write all temp files, then swap them into place together.

    `fail_at` is a test hook for crash simulation: "after_temp" (temps written, nothing replaced),
    "mid_replace" (half replaced), "after_replace" (all replaced, before anything else runs)."""

    def __init__(self):
        self._items: dict[Path, bytes] = {}

    def add(self, path: Path, data: bytes) -> None:
        self._items[Path(path)] = data

    def add_json(self, path: Path, obj: BaseModel | dict | list) -> None:
        self.add(path, to_json_bytes(obj))

    def paths(self) -> list[Path]:
        return list(self._items)

    def __len__(self) -> int:
        return len(self._items)

    def run(self, fail_at: str | None = None) -> list[Path]:
        staged = [(p, _write_tmp(p, data)) for p, data in sorted(self._items.items())]
        if fail_at == "after_temp":
            raise SimulatedCrash("after_temp")
        half = len(staged) // 2
        for i, (path, tmp) in enumerate(staged):
            if fail_at == "mid_replace" and i == half and len(staged) > 1:
                raise SimulatedCrash("mid_replace")
            os.replace(tmp, path)
        for d in {p.parent for p, _ in staged}:
            _fsync_dir(d)
        if fail_at == "after_replace":
            raise SimulatedCrash("after_replace")
        return [p for p, _ in staged]


class SimulatedCrash(RuntimeError):
    """Raised only by the StagedWrites test hook."""


def remove_orphan_temps(root: Path, skip: tuple[str, ...] = (".git", "vectors", "text")) -> list[Path]:
    """Delete leftover `*.tmp.<pid>` files from interrupted writes (never inside git or index engine folders)."""
    removed = []
    for p in Path(root).rglob("*.tmp.*"):
        if any(part in skip for part in p.relative_to(root).parts):
            continue
        if p.is_file():
            p.unlink()
            removed.append(p)
    return removed
