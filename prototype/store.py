"""Single-file JSON store per user. Deliberately simple (prototype, D-013): links stored once,
no git, no tiers on disk. Atomic save via temp+rename; one process-wide lock."""
import json
import os
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

import config
import kbtrace as trace

LOCK = threading.RLock()


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:6]}"


class Store:
    def __init__(self, user: str = "glen"):
        self.dir = config.DATA_DIR / user
        self.dir.mkdir(parents=True, exist_ok=True)
        self.path = self.dir / "store.json"
        self.version = 0
        self._names: dict | None = None
        self._names_version = -1
        self.vec_path = self.dir / "vectors.npz"
        if self.path.exists():
            self.d = json.loads(self.path.read_text())
        else:
            self.d = {"entities": {}, "links": {}, "sources": {}, "proposals": {},
                      "answers": {}, "events": [], "identity_links": []}
            me = self._make_entity("person", config.ME_NAME, aliases=["me", "I", "Glen"],
                                   attributes={"note": "the user who owns this memory"})
            me["id"] = "me"
            self.d["entities"] = {"me": me}
            self.save()
        self._vec_ids: list[str] = []
        self._vecs = np.zeros((0, 384), dtype=np.float32)
        self._vec_text: dict[str, str] = {}
        if self.vec_path.exists():
            z = np.load(self.vec_path, allow_pickle=True)
            self._vec_ids = list(z["ids"])
            self._vecs = z["vecs"]
            self._vec_text = dict(zip(self._vec_ids, z["texts"]))

    # ---- persistence -------------------------------------------------
    def save(self) -> None:
        with LOCK:
            self.version += 1  # derived lookups (name index) rebuild lazily after a write
            tmp = self.path.with_suffix(f".tmp.{os.getpid()}")
            tmp.write_text(json.dumps(self.d, indent=1, sort_keys=True, ensure_ascii=False))
            os.replace(tmp, self.path)

    def _save_vecs(self) -> None:
        tmp = self.dir / f"vectors.tmp.{os.getpid()}.npz"
        np.savez(tmp, ids=np.array(self._vec_ids, dtype=object), vecs=self._vecs,
                 texts=np.array([self._vec_text[i] for i in self._vec_ids], dtype=object))
        os.replace(tmp, self.vec_path)

    # ---- entities ----------------------------------------------------
    def _make_entity(self, type_: str, name: str, aliases=None, attributes=None) -> dict:
        return {"id": new_id("ent"), "type": type_, "name": name, "aliases": aliases or [],
                "attributes": attributes or {}, "tombstone": False, "merged_into": None,
                "created_at": now(), "updated_at": now(), "sources": []}

    def entities(self, live_only=True) -> list[dict]:
        return [e for e in self.d["entities"].values() if not (live_only and e["tombstone"])]

    def entity(self, eid: str, follow_merges=True) -> dict | None:
        e = self.d["entities"].get(eid)
        hops = 0
        while follow_merges and e and e.get("merged_into") and hops < 10:
            e = self.d["entities"].get(e["merged_into"])
            hops += 1
        return e

    def links_of(self, eid: str, include_inactive=False) -> list[dict]:
        out = []
        for l in self.d["links"].values():
            if eid not in (l["from_id"], l["to_id"]):
                continue
            if not include_inactive and (l["status"] != "active" or l.get("valid_to")):
                continue
            out.append(l)
        return out

    def card(self, e: dict, include_inactive=True) -> str:
        """Readable text for an entity (prompt context + embedding text). Mirrors the plan's .md sidecar."""
        lines = [f"{e['name']} ({e['type']}) [{e['id']}]"]
        if e["aliases"]:
            lines.append("aliases: " + ", ".join(e["aliases"]))
        for k, v in e["attributes"].items():
            lines.append(f"- {k}: {v}")
        for l in self.links_of(e["id"], include_inactive=include_inactive):
            lines.append("  " + self.link_line(l))
        return "\n".join(lines)

    def link_line(self, l: dict) -> str:
        f = self.entity(l["from_id"]) or {"name": "?", "type": "?"}
        t = self.entity(l["to_id"]) or {"name": "?", "type": "?"}
        attrs = ", ".join(f"{k}={v}" for k, v in l["attributes"].items())
        when = f"{l.get('valid_from') or '?'} → {l.get('valid_to') or 'present'}"
        state = "" if l["status"] == "active" and not l.get("valid_to") else f" [{l['status'] if l['status'] != 'active' else 'ended'}]"
        return (f"{l['id']}: {f['name']} ({f['type']}) -[{l['type']}{' ' + attrs if attrs else ''}]-> "
                f"{t['name']} ({t['type']}) | {when}{state} | src {l['source_id']}")

    # ---- name index (D-017) -------------------------------------------
    # normalised name/alias → entity ids, plus a sorted key list for prefix lookups. Rebuilt lazily after
    # writes; lookups are dict gets / binary searches, independent of store size (the real system keeps a
    # persistent index instead of rebuilding).
    @staticmethod
    def norm_name(text: str) -> str:
        return " ".join(text.lower().strip().split())

    def name_index(self) -> dict:
        with LOCK:
            if self._names is None or self._names_version != self.version:
                exact: dict[str, set] = {}
                for e in self.entities():
                    keys = {self.norm_name(n) for n in [e["name"], *e["aliases"]] if n and n.strip()}
                    for k in keys:
                        exact.setdefault(k, set()).add(e["id"])
                self._names = {"exact": exact, "keys": sorted(exact)}
                self._names_version = self.version
            return self._names

    def lookup_exact(self, text: str) -> set:
        return set(self.name_index()["exact"].get(self.norm_name(text), ()))

    def lookup_prefix(self, text: str, limit: int = 20) -> dict[str, set]:
        """Names that start with `text` (e.g. 'dev' → 'devin'), via binary search on the sorted keys."""
        import bisect
        idx, t = self.name_index(), self.norm_name(text)
        out, i = {}, bisect.bisect_left(idx["keys"], t)
        while i < len(idx["keys"]) and idx["keys"][i].startswith(t) and len(out) < limit:
            out[idx["keys"][i]] = idx["exact"][idx["keys"][i]]
            i += 1
        return out

    # ---- vectors -----------------------------------------------------
    def refresh_vectors(self, eids: list[str] | None = None) -> None:
        from embed import embed
        with LOCK:
            targets = [self.d["entities"][i] for i in (eids or self.d["entities"].keys()) if i in self.d["entities"]]
            todo = []
            for e in targets:
                text = self.card(e, include_inactive=False)
                if self._vec_text.get(e["id"]) != text:
                    todo.append((e["id"], text))
            if not todo:
                return
            with trace.step("entity_vectors", "re-embed changed entities", count=len(todo)) as st:
                vecs = embed([t for _, t in todo])
                st["output"] = [{"id": i, "name": self.d["entities"][i]["name"]} for i, _ in todo]
                st["summary"] = f"{len(todo)} entities re-embedded"
            idx = {i: n for n, i in enumerate(self._vec_ids)}
            for (eid, text), v in zip(todo, vecs):
                if eid in idx:
                    self._vecs[idx[eid]] = v
                else:
                    self._vec_ids.append(eid)
                    self._vecs = np.vstack([self._vecs, v[None, :]])
                    idx[eid] = len(self._vec_ids) - 1
                self._vec_text[eid] = text
            self._save_vecs()

    def vector_search(self, text: str, k: int = 10, types: set | None = None) -> list[tuple[str, float]]:
        from embed import embed
        with trace.step("entity_vectors", "nearest entities by meaning", query=text[:300], k=k,
                        types=sorted(types) if types else "any") as st:
            if not self._vec_ids:
                st["summary"] = "index empty"
                return []
            q = embed([text])[0]
            sims = self._vecs @ q
            order = np.argsort(-sims)[: k * (10 if types else 2)]
            out = []
            for i in order:
                eid = self._vec_ids[i]
                e = self.d["entities"].get(eid)
                if e and not e["tombstone"] and (not types or e["type"] in types):
                    out.append((eid, float(sims[i])))
                if len(out) >= k:
                    break
            st["output"] = [{"id": i, "name": self.d["entities"][i]["name"], "type": self.d["entities"][i]["type"],
                             "similarity": round(v, 3)} for i, v in out]
            st["summary"] = f"{len(out)} of {len(self._vec_ids)} vectors; top {out[0][1]:.2f}" if out else "no hits"
            return out
