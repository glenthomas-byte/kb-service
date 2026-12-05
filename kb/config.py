"""Configuration: config.yaml at the deployment root (path from KB_CONFIG), merged over built-in defaults;
per-user threshold overrides in users/<id>/knowledge/config.yaml. KB_USERS_ROOT overrides storage.users_root.
config.local.yaml next to it (path: KB_CONFIG_LOCAL; git-ignored) is merged over it: secrets and this machine's
own settings (D-057).

Any setting can come from the environment (plan 13.5): KB__<SECTION>__<KEY>=<value>, e.g. KB__AUTH__MODE=token,
KB__SERVER__HOST=0.0.0.0, KB__STORAGE__USERS_ROOT=/data/users; values are read as YAML (numbers, true/false, lists)."""
import copy
import os
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(os.environ.get("KB_ROOT") or Path(__file__).resolve().parent.parent)   # the deployment root (config.yaml, web/)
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
    if path is None:                      # secrets and this machine's own settings, git-ignored (D-057)
        local = Path(os.environ.get("KB_CONFIG_LOCAL") or p.with_name("config.local.yaml"))
        if local.exists():
            cfg = _merge(cfg or {}, yaml.safe_load(local.read_text()) or {})
    for k, v in sorted(os.environ.items()):
        if k.startswith("KB__") and len(parts := k[4:].lower().split("__")) >= 2:
            node = cfg
            for part in parts[:-1]:
                if not isinstance(node.get(part), dict):
                    node[part] = {}
                node = node[part]
            node[parts[-1]] = yaml.safe_load(v)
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


def content_root() -> Path | None:
    """Where every user's content area lives when it is not inside the user's folder (storage.content_root,
    D-024 item 3): a larger disk or a mounted remote one. None = users/<id>/content."""
    r = get("storage", "content_root", default=None)
    if not r:
        return None
    r = Path(r)
    return r if r.is_absolute() else (ROOT / r).resolve()
