"""Schema priors (Phase 14, plan A.14, D-043): common world knowledge about relationships, shared by every user
(kb/schema/priors.json, from schema.org and Wikidata properties), applied over each user's own data.

  type hierarchy   a school is an organization, a city a place: a relation allowed for the parent type works for
                   a user's own child type (registry.validate_link)
  chains           lives in Boulder + Boulder is in Colorado → lives in Colorado; works at a team that is part of
                   Acme → works within Acme; located_in and part_of are transitive
  family           what someone is to someone, worked out both ways and through one person: Ana is Dev's sister,
                   Leo is Ana's son → Leo is Dev's nephew
  expectations     usually one current employer, one home, one spouse: more than that is pointed out

Derived facts are worked out when a question is asked and given as facts marked "inferred", with the facts they
come from; they are never stored, and an answer citing one says so (caveat). The owner can switch any prior off
(knowledge/priors.json, `priors_set`)."""
import hashlib
import json
from functools import lru_cache
from pathlib import Path

from kb.store import files

PATH = Path(__file__).with_name("priors.json")
MAX_INFERRED = 30
CHAIN_DEPTH = 4


@lru_cache(maxsize=1)
def shared() -> dict:
    return json.loads(PATH.read_text())


def _user_file(kp) -> Path:
    return kp.root / "priors.json"


def off(kp) -> set[str]:
    p = _user_file(kp)
    return set(files.read_json(p).get("off", [])) if p.exists() else set()


def all_ids() -> list[str]:
    d = shared()
    return [d["type_parents"]["id"], *(r["id"] for r in d["relations"]), *(c["id"] for c in d["chains"]),
            d["family"]["id"], *(e["id"] for e in d["expectations"])]


def describe(kp) -> list[dict]:
    d, no = shared(), off(kp)
    rows = [{"id": d["type_parents"]["id"], "what": "kinds of entry within kinds (school → organization, city → "
             "place …)", "source": d["type_parents"]["source"]}]
    rows += [{"id": r["id"], "what": f"{r['relation']} goes both ways", "source": r["source"]} for r in d["relations"]]
    rows += [{"id": c["id"], "what": f"{c['first']} then {c['then']} → {c['gives']}", "source": c["source"]}
             for c in d["chains"]]
    rows.append({"id": d["family"]["id"], "what": "family relations both ways and through one person "
                 "(sister's son → nephew)", "source": d["family"]["source"]})
    rows += [{"id": e["id"], "what": e["note"].split(";")[0].replace("{a} ", ""), "source": e["source"]}
             for e in d["expectations"]]
    return [{**r, "on": r["id"] not in no} for r in rows]


def set_on(user_id: str, prior_id: str, on: bool) -> list[dict]:
    from kb.services.context import ctx
    from kb.services.errors import KbError
    from kb.store import git
    if prior_id not in all_ids():
        raise KbError("validation", f"no prior called {prior_id!r}", "see priors_get for their ids")
    c = ctx(user_id)
    p = _user_file(c.kp)
    with files.UserLock(c.kp.root):
        now = off(c.kp)
        now = (now - {prior_id}) if on else (now | {prior_id})
        files.write_json(p, {"off": sorted(now)})
        git.commit(c.kp.root, f"user: prior {prior_id} {'on' if on else 'off'}", [p])
    return describe(c.kp)


def type_parents(kp) -> dict[str, str]:
    d = shared()["type_parents"]
    return {} if d["id"] in off(kp) else dict(d["parents"])


# ---------------------------------------------------------------- question time
def _fid(rule: str, ids: list[str]) -> str:
    return "inf_" + hashlib.sha1((rule + "|" + "|".join(ids)).encode()).hexdigest()[:16]


def _current(l, ref: str) -> bool:
    from kb.retrieve.gather import _ended
    return l.status.value not in ("retracted",) and l.expired_at is None and not _ended(l.valid_to, ref, l.ended_by)


class _Graph:
    """Entries loaded once per question."""
    def __init__(self, c, loaded: dict, names: dict):
        self.c, self.loaded, self.names = c, dict(loaded), names

    def node(self, i):
        from kb.store import nodes
        if i not in self.loaded:
            try:
                self.loaded[i] = nodes.load_node(self.c.kp, i)
            except nodes.NodeNotFound:
                self.loaded[i] = None
        e = self.loaded[i]
        if e is not None:
            self.names.setdefault(i, e.name)
        return e

    def name(self, i) -> str:
        self.node(i)
        return self.names.get(i, "?")


def _fam():
    f = shared()["family"]
    group = {w: g for g, ws in f["groups"].items() for w in ws}
    return f, group


def _family_view(g: _Graph, who: str, ref: str) -> list[tuple[str, str, str | None, object]]:
    """(other id, group, gender of other or None, link) — what each relative is to `who`, both directions."""
    f, group = _fam()
    e = g.node(who)
    out = []
    for l in (e.links if e else []):
        if l.type != "related_to" or not _current(l, ref):
            continue
        word = str(l.attributes.get("relation", "")).strip().casefold()
        grp = group.get(word)
        if not grp:
            continue
        if l.from_id == who:                               # the other is who's <word>
            sex = "f" if word in f["female"] else "m" if word in f["male"] else None
            out.append((l.to_id, grp, sex, l))
        else:                                              # who is the other's <word>
            out.append((l.from_id, f["inverse"][grp], None, l))
    return out


def _word(grp: str, sex: str | None) -> str:
    f, _ = _fam()
    if sex and (w := f["gendered"].get(grp, {}).get(sex)):
        return w
    return f["neutral"].get(grp, grp)


def _fact(fid, a, typ, b, attrs, text, because, rule, sources):
    from kb.retrieve.gather import Fact
    return Fact(id=fid, text=text, type=typ, from_id=a, to_id=b, attributes=attrs, status="inferred",
                source_ids=list(dict.fromkeys(sources)), inferred_from=because, rule=rule)


def infer(c, facts: list, main: set[str], loaded: dict, names: dict, ref: str) -> tuple[list, list[str]]:
    """Inferred facts and notes for the entries asked about, from the facts gathered (and one more step out)."""
    d, no = shared(), off(c.kp)
    g = _Graph(c, loaded, names)
    have = {(f.from_id, f.type, f.to_id) for f in facts}
    out, notes = [], []

    # chains: X r1 Y, Y r2 … Z → X gives Z
    for ch in d["chains"]:
        if ch["id"] in no:
            continue
        for f in facts:
            if f.type != ch["first"] or f.from_id not in main or f.ended or f.status == "disputed":
                continue
            frontier, seen, path = [(f.to_id, [f.id], [*f.source_ids])], {f.from_id, f.to_id}, None
            for _ in range(CHAIN_DEPTH):
                nxt = []
                for y, because, srcs in frontier:
                    e = g.node(y)
                    for l in (e.links if e else []):
                        if l.type != ch["then"] or l.from_id != y or l.to_id in seen or not _current(l, ref):
                            continue
                        seen.add(l.to_id)
                        z = l.to_id
                        bec = [*because, l.id]
                        src = [*srcs, *(p.source_id for p in l.provenance)]
                        if (f.from_id, ch["gives"], z) not in have:
                            have.add((f.from_id, ch["gives"], z))
                            via = g.name(y)
                            out.append(_fact(_fid(ch["id"], bec), f.from_id, ch["gives"], z, {},
                                             f"{g.name(f.from_id)} {ch['gives']} {g.name(z)} [inferred: "
                                             + ch["text"].format(c=g.name(z), b=via) + "]", bec, ch["id"], src))
                        nxt.append((z, bec, src))
                frontier = nxt

    # family: both directions, and through one person
    fam_id = d["family"]["id"]
    if fam_id not in no:
        comp = {(a, b): r for a, b, r in d["family"]["compose"]}
        for s in main:
            view = _family_view(g, s, ref)
            for other, grp, sex, l in view:
                if l.from_id != s:                         # stated from the other side: say it from s's side
                    w = _word(grp, sex)
                    key = (s, "related_to", other, w)
                    if key not in have:
                        have.add(key)
                        out.append(_fact(_fid(fam_id, [l.id, s]), s, "related_to", other, {"relation": w},
                                         f"{g.name(s)} related_to {g.name(other)} (relation: {w}) [inferred: "
                                         f"{g.name(other)} is {g.name(s)}'s {w}]", [l.id], fam_id,
                                         [p.source_id for p in l.provenance]))
                for far, grp2, sex2, l2 in _family_view(g, other, ref):
                    if far == s or (grp, grp2) not in comp:
                        continue
                    res = comp[(grp, grp2)]
                    w = _word(res, sex2)
                    if any(o == far for o, *_ in view):
                        continue                           # already a stated relative
                    key = (s, "related_to", far, w)
                    if key in have:
                        continue
                    have.add(key)
                    out.append(_fact(_fid(fam_id, [l.id, l2.id]), s, "related_to", far, {"relation": w},
                                     f"{g.name(s)} related_to {g.name(far)} (relation: {w}) [inferred: "
                                     f"{g.name(far)} is {g.name(s)}'s {w}, through {g.name(other)}]",
                                     [l.id, l2.id], fam_id,
                                     [*(p.source_id for p in l.provenance), *(p.source_id for p in l2.provenance)]))

    # expectations
    _, group = _fam()
    for ex in d["expectations"]:
        if ex["id"] in no:
            continue
        for s in main:
            cur = [f for f in facts if f.type == ex["relation"] and f.from_id == s and not f.ended and not f.planned
                   and f.status != "disputed"
                   and (not ex.get("relation_group")
                        or group.get(str(f.attributes.get("relation", "")).casefold()) == ex["relation_group"])]
            if len(cur) > ex["current_max"]:
                notes.append(ex["note"].format(a=g.name(s), n=len(cur)) + f" ({', '.join(f.id for f in cur)})")
    return out[:MAX_INFERRED], notes
