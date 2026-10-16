"""Configuration: config.yaml at the deployment root (path from KB_CONFIG), merged over built-in defaults;
per-user threshold overrides in users/<id>/knowledge/config.yaml. KB_USERS_ROOT overrides storage.users_root."""
import copy
import os
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
_cache: dict | None = None


def _merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        out[k] = _merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def load(path: str | Path | None = None, *, reload: bool = False) -> dict[str, Any]:
    global _cache
    if _cache is not None and not reload and path is None:
        return _cache
    p = Path(path or os.environ.get("KB_CONFIG", ROOT / "config.yaml"))
    cfg = yaml.safe_load(p.read_text()) if p.exists() else {}
    if os.environ.get("KB_USERS_ROOT"):
        cfg.setdefault("storage", {})["users_root"] = os.environ["KB_USERS_ROOT"]
    if path is None:
        _cache = cfg
    return cfg


def get(*keys: str, default: Any = None, user_dir: Path | None = None) -> Any:
    """config.get("storage", "inline_links_max"); per-user overrides apply when user_dir is given."""
    cfg = load()
    if user_dir is not None:
        override = Path(user_dir) / "knowledge" / "config.yaml"
        if override.exists():
            cfg = _merge(cfg, yaml.safe_load(override.read_text()) or {})
    cur: Any = cfg
    for k in keys:
        if not isinstance(cur, dict) or k not in cur:
            return default
        cur = cur[k]
    return cur


def users_root() -> Path:
    r = Path(os.environ.get("KB_USERS_ROOT") or get("storage", "users_root", default="./users"))
    return r if r.is_absolute() else (ROOT / r).resolve()
