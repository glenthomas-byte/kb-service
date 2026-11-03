"""Encryption at rest (plan 13.6, D-038 item 3): the disk's own. Checked at start and shown on Status: a warning when
the data folder is not on an encrypted volume (macOS: FileVault on that volume; Linux: a dm-crypt device), never a
refusal. The service does not encrypt files itself."""
import platform
import plistlib
import subprocess
from functools import lru_cache
from pathlib import Path


def _run(*args: str) -> str | None:
    try:
        r = subprocess.run(args, capture_output=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.stdout.decode(errors="ignore") if r.returncode == 0 else None


def _mount_point(path: Path) -> str | None:
    out = _run("df", "-P", str(path))
    return out.strip().splitlines()[-1].split()[-1] if out else None


def _macos(path: Path) -> dict:
    mount = _mount_point(path)
    raw = _run("diskutil", "info", "-plist", mount) if mount else None
    if raw is None:
        return {"encrypted": None, "how": "FileVault", "detail": f"could not read the volume of {path}"}
    info = plistlib.loads(raw.encode())
    on = bool(info.get("FileVault") or info.get("Encrypted"))
    return {"encrypted": on, "how": "FileVault", "detail": f"volume {mount}"}


def _linux(path: Path) -> dict:
    src = _run("findmnt", "-no", "SOURCE", "-T", str(path))
    if not src:
        return {"encrypted": None, "how": "dm-crypt", "detail": f"could not find the device of {path}"}
    src = src.strip()
    kinds = _run("lsblk", "-sno", "TYPE", src) or ""
    return {"encrypted": "crypt" in kinds.split(), "how": "dm-crypt", "detail": f"device {src}"}


@lru_cache(maxsize=8)
def check(path: str) -> dict:
    """{"encrypted": True | False | None (unknown), "how", "detail"} for the volume holding `path`."""
    p = Path(path)
    while not p.exists() and p != p.parent:
        p = p.parent
    system = platform.system()
    if system == "Darwin":
        return _macos(p)
    if system == "Linux":
        return _linux(p)
    return {"encrypted": None, "how": None, "detail": f"not checked on {system}"}


def warning(path: str) -> str | None:
    c = check(path)
    if c["encrypted"] is False:
        return (f"the data folder is not on an encrypted volume ({c['detail']}); turn on "
                f"{'FileVault' if c['how'] == 'FileVault' else 'disk encryption'} (plan 13.6)")
    if c["encrypted"] is None:
        return f"could not check whether the data folder is encrypted ({c['detail']})"
    return None
