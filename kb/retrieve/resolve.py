"""Stage 2 — resolve (plan 5.3): each thing named in the question → the entries it may mean. Lookups only (D-018),
through the same name search as the find tool: exact name or nickname of the preferred type, then other types,
names that start the same, near-spellings, meaning search.

  - "me" → the owner's own entry
  - clear matches (exact name / nickname / dotted table name / a person's first name) win over vague ones
    (other prefixes, spellings, meaning)
  - several equally good matches are all kept and marked ambiguous ("Sam" → Sam Okafor and Sam Patel)
  - an entry with a suspected duplicate brings it along as "possibly the same" (identity links, Phase 4.5)
  - merged-away entries are not in the name index; their names live on as nicknames of the kept entry"""
from pydantic import BaseModel, Field

from kb import trace
from kb.retrieve.query_plan import QueryPlan
from kb.schema.models import IdentityLink
from kb.services import read
from kb.services.context import ctx
from kb.store import files, names, nodes

MAX_MATCHES = 5
CLEAR = 95                       # exact / alias / dotted-name scores from find (100; other types ×0.9 → 90)
NEAR = 15                        # vague matches within this of the best are kept together


class Match(BaseModel):
    id: str
    type: str
    name: str
    score: float
    method: str                  # exact | alias | segment | prefix | fuzzy | vector | me | possibly_same
    label: str = ""
    possibly_same_as: str | None = None   # for method possibly_same: the match it may duplicate
    clear: bool = True                    # False: only a loose match (other prefix, spelling, meaning)


class Resolved(BaseModel):
    text: str
    type: str | None = None
    role: str = "subject"
    matches: list[Match] = Field(default_factory=list)
    ambiguous: bool = False
    note: str | None = None


def _me(c) -> Match | None:
    hits = names.lookup(c.kp, "me", {"person"}, c.split)
    if len({h.id for h in hits}) != 1:
        return None
    e = nodes.load_node(c.kp, hits[0].id)
    return Match(id=e.id, type=e.type, name=e.name, score=100, method="me", label=(e.summary or e.name)[:80])


def _suspected(c) -> list[IdentityLink]:
    d = c.kp.record_dir("identity_links")
    if not d.exists():
        return []
    return [x for x in (files.read_json(p, IdentityLink) for p in d.glob("*.json"))
            if x.relation == "same_as" and x.status == "suspected"]


def _in_scope(c, scope, eid: str) -> bool:
    try:
        return scope.entity_ok(nodes.load_node(c.kp, eid))
    except nodes.NodeNotFound:
        return False


def resolve(user_id: str, plan: QueryPlan, wide: bool = False, scope=None) -> list[Resolved]:
    """wide: keep vague matches even when a clear one exists (the second pass). scope (kb.contexts.Scope): only
    entries of the context asked about, none of an archived one (D-044)."""
    c = ctx(user_id)
    out: list[Resolved] = []
    with trace.step("entity_match", "who or what the question means", mentions=len(plan.mentions)) as st:
        suspected = _suspected(c)
        left_out: dict[str, list] = {}                  # per mention: matches in another context (the request view)
        for m in plan.mentions:
            r = Resolved(text=m.text, type=m.type, role=m.role)
            if m.text == "me":
                me = _me(c)
                r.matches = [me] if me else []
                r.note = None if me else "the owner has no entry of their own yet"
                out.append(r)
                continue
            found = read.find(user_id, m.text, m.type, limit=10, use_vectors=True).matches
            if scope is not None and scope.narrows:
                kept = [x for x in found if _in_scope(c, scope, x.id)]
                left_out[m.text] = [{"name": x.name, "type": x.type, "score": x.score}
                                    for x in found if x not in kept][:10]
                found = kept
            first = names.name_key(m.text) + " "
            clear = [x for x in found if x.score >= CLEAR
                     or (m.type is None and x.method in ("exact", "alias", "segment"))
                     or (" " not in m.text.strip() and x.type == "person" and x.method == "prefix"
                         and names.name_key(x.name).startswith(first))]          # first name: Sam → Sam Patel
            loose = not clear
            if clear and not wide:
                keep = clear
            elif found:
                best = found[0].score
                keep = [x for x in found if x.score >= best - NEAR] if not wide else found
            else:
                keep = []
            keep = keep[:MAX_MATCHES]
            clear_ids = {x.id for x in clear}
            r.matches = [Match(id=x.id, type=x.type, name=x.name, score=x.score, method=x.method, label=x.label,
                               clear=x.id in clear_ids) for x in keep]
            r.ambiguous = len([x for x in r.matches if x.clear]) > 1
            if not r.matches:
                r.note = f"nothing in memory is called {m.text!r}"
            elif loose:
                r.note = (f"nothing in memory is called {m.text!r}; closest: "
                          + ", ".join(x.name for x in r.matches[:3]) + " (loose matches)")
            elif r.ambiguous:
                r.note = f"{m.text!r} may mean {len(r.matches)} different entries"
            have = {x.id for x in r.matches}
            for il in suspected:                                    # possible duplicates come along
                for a, b in ((il.a_id, il.b_id), (il.b_id, il.a_id)):
                    if a in have and b not in have:
                        try:
                            e = nodes.load_node(c.kp, b, follow_merges=False)
                        except nodes.NodeNotFound:
                            continue
                        if not e.tombstone and (scope is None or scope.entity_ok(e)):
                            r.matches.append(Match(id=e.id, type=e.type, name=e.name, score=0, method="possibly_same",
                                                   label=(e.summary or e.name)[:80], possibly_same_as=a,
                                                   clear=False))
                            have.add(e.id)
            out.append(r)
        st["output"] = [{"text": r.text, "matches": [f"{x.name} ({x.type}, {x.method})" for x in r.matches],
                         "ambiguous": r.ambiguous,
                         "found": [{"name": x.name, "type": x.type, "method": x.method, "score": x.score,
                                    "clear": x.clear, "possibly_same_as": x.possibly_same_as} for x in r.matches],
                         "left_out_other_context": left_out.get(r.text, []), "note": r.note} for r in out]
        st["summary"] = ", ".join(f"{r.text} → {len([x for x in r.matches if x.method != 'possibly_same'])}"
                                  for r in out) or "no mentions"
    return out
