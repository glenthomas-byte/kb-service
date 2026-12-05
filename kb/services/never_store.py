"""Never-store rules (D-059): messages matching the owner's rules are dropped at the doorway, before anything is saved.

  knowledge/never_store.json   the rules (truth, in git): name, level, conditions.
  never_store_counts.json      per rule: how many messages it dropped and when it last matched (state, not history;
                               nothing about the messages themselves).

- **Code only.** A rule matches with the routing rules' conditions (D-056): from, to, label, channel, subject, text.
  Within one condition any value counts; all the conditions given must hold. Phrases match whole, ignoring capitals.
- **Levels, within the context hierarchy.** `everywhere` (every message, in any context, walls made later too), a
  wall (it and all its compartments) or a compartment (only it). A message is checked against its own context, the
  wall above it, and everywhere.
- **Every rule needs a confirmed level, never guessed.** Only the owner adds or changes rules (the web); AI apps may
  only suggest one, which the owner confirms in review.
- **Order at the doorway** (kb.services.ingest): the message's context → these rules → secrets removed (D-058) → saved.
"""
import re
from types import SimpleNamespace

from pydantic import BaseModel, Field

from kb import contexts, timeutil
from kb.ids import uuid7
from kb.services.context import ctx
from kb.services.errors import KbError, not_found
from kb.store import files

EVERYWHERE = "everywhere"
FIELDS = ("from", "to", "label", "channel", "subject", "text")


class NeverRule(BaseModel):
    id: str
    name: str = Field(..., min_length=1, max_length=80)          # shown in replies: "rule 'HR' matched"
    level: str                                                  # "everywhere" or a context id
    when: dict[str, list[str]]
    starter: str | None = None                                  # the starter list it came from, if any
    created_at: str
    created_by: str = "owner"                                   # owner, or "suggested by <app>, confirmed"


class NeverRules(BaseModel):
    rules: list[NeverRule] = Field(default_factory=list)


class Count(BaseModel):
    dropped: int = 0
    last_matched: str | None = None


# ---------------------------------------------------------------- files
def _path(kp):
    return kp.root / "never_store.json"


def _counts_path(kp):
    return kp.root.parent / "never_store_counts.json"


def load(kp) -> NeverRules:
    p = _path(kp)
    return files.read_json(p, NeverRules) if p.exists() else NeverRules()


def _save(kp, r: NeverRules, message: str) -> None:
    from kb.store import git
    p = _path(kp)
    files.write_json(p, r.model_dump(mode="json"))
    git.commit(kp.root, message, [p])


def counts(kp) -> dict[str, Count]:
    p = _counts_path(kp)
    if not p.exists():
        return {}
    return {k: Count.model_validate(v) for k, v in files.read_json(p).items()}


def record(kp, hits: dict[str, int]) -> None:
    """Add to the rules' counts (how many dropped, when last): nothing about the messages."""
    if not hits:
        return
    now = timeutil.iso(timeutil.now_utc())
    with files.UserLock(kp.root.parent):
        c = counts(kp)
        for rid, n in hits.items():
            x = c.get(rid, Count())
            c[rid] = Count(dropped=x.dropped + n, last_matched=now)
        files.write_json(_counts_path(kp), {k: v.model_dump() for k, v in c.items()})


# ---------------------------------------------------------------- matching
def applies(cx: contexts.Contexts, rule: NeverRule, context: str) -> bool:
    """Whether a rule's level covers a message in `context` (its own context, the wall above, or everywhere)."""
    if rule.level == EVERYWHERE:
        return True
    if not cx.get(rule.level):
        return False
    level, here = cx.canonical(rule.level), cx.canonical(context)
    return level == here or level == cx.wall(here)


_SLACK_HEAD = re.compile(r"^\[#([^\]]+)\] (?:thread started|replies in thread)")
_SUBJECT_HEAD = re.compile(r"^\[(?:email|calendar|call)\] (.*)$")


def fields_of_raw(it) -> dict:
    """Rule fields of an arriving item (RawItem): people from its headers, labels and channel as given, the subject
    from the first line the connectors write ("[email] <subject>", "[#channel] thread started…")."""
    from kb.services.sources import _people
    first = (it.text.split("\n", 1)[0] if it.text else "")
    slack = _SLACK_HEAD.match(first)
    subj = _SUBJECT_HEAD.match(first)
    return {"from": _people([it.author]), "to": _people(it.participants), "labels": list(it.labels or []),
            "channel": it.channel_name or (slack.group(1) if slack else ""),
            "subject": subj.group(1) if subj else "", "text": it.text}


def matches(rule: NeverRule, f: dict) -> bool:
    from kb.services.sources import rule_matches
    if not any(v.strip() for vs in rule.when.values() for v in vs):
        return False                                            # a rule with no conditions never matches
    return rule_matches(SimpleNamespace(when=rule.when), f)


def first_match(cx: contexts.Contexts, rules: NeverRules, it, context: str) -> NeverRule | None:
    """The first rule (in the owner's order) that covers this item's context and matches it."""
    mine = [r for r in rules.rules if applies(cx, r, context)]
    if not mine:
        return None
    f = fields_of_raw(it)
    return next((r for r in mine if matches(r, f)), None)


def summary(dropped: dict[str, int]) -> str:
    """'2 messages not stored: rule 'HR' matched'."""
    n = sum(dropped.values())
    names = ", ".join(f"'{k}'" for k in dropped)
    return f"{n} message{'s' if n != 1 else ''} not stored: never-store rule{'s' if len(dropped) > 1 else ''} " \
           f"{names} matched"


# ---------------------------------------------------------------- the owner's rules
class RuleOut(BaseModel):
    id: str
    name: str
    level: str
    level_label: str
    when: dict[str, list[str]]
    starter: str | None = None
    created_at: str
    created_by: str
    dropped: int = 0
    last_matched: str | None = None


# Starter lists (offered, off until the owner switches one on and chooses its level). Phrases rather than single
# words where possible, so "pipeline health check" or "contract termination clause" are not caught.
STARTERS = {
    "health": {"name": "Health", "description": "medical matters: diagnoses, treatment, appointments, results",
               "when": {"text": ["my diagnosis", "diagnosed with", "prescription", "medical leave", "sick leave",
                                 "therapy session", "my therapist", "test results", "blood test", "biopsy",
                                 "medical appointment", "doctor's appointment", "mental health"]}},
    "hr": {"name": "HR", "description": "personnel matters: discipline, pay reviews, leaving",
           "when": {"text": ["disciplinary", "performance improvement plan", "grievance", "salary review",
                             "compensation review", "termination of employment", "redundancy", "severance",
                             "written warning", "hr investigation", "exit interview"]}},
    "legal": {"name": "Legal", "description": "legal advice and disputes",
              "when": {"text": ["privileged and confidential", "attorney-client", "legal privilege", "settlement offer",
                                "without prejudice", "cease and desist", "litigation hold", "court hearing",
                                "subpoena"]}},
    "money": {"name": "Money", "description": "bank and tax documents, account details",
              "when": {"text": ["bank statement", "account number", "sort code", "routing number", "tax return",
                                "payslip", "pay stub", "credit report", "mortgage statement", "pension statement"]}},
}


class StarterOut(BaseModel):
    id: str
    name: str
    description: str
    when: dict[str, list[str]]
    on_at: list[str] = Field(default_factory=list)              # levels where the owner switched it on


class RulesOut(BaseModel):
    rules: list[RuleOut] = Field(default_factory=list)
    starters: list[StarterOut] = Field(default_factory=list)
    levels: list[dict] = Field(default_factory=list)            # where a rule can go: everywhere, walls, compartments
    fields: dict[str, str] = Field(default_factory=dict)


def _label(cx, level: str) -> str:
    if level == EVERYWHERE or cx is None:
        return "Everywhere" if level == EVERYWHERE else level
    return cx.label(level) if cx.get(level) else f"{level} (gone)"


def _levels(cx) -> list[dict]:
    out = [{"id": EVERYWHERE, "label": "Everywhere", "compartment": False}]
    for w in (x for x in cx.live() if not x.parent and not x.archived):
        out.append({"id": w.id, "label": w.name, "compartment": False})
        out += [{"id": x.id, "label": x.name, "compartment": True, "private": x.private}
                for x in cx.compartments(w.id) if not x.archived]
    return out


def _level(cx, level: str | None) -> str:
    """A confirmed level: everywhere or a live context. Never guessed: none given is refused."""
    if not level or not level.strip():
        raise KbError("validation", "a never-store rule needs its level: everywhere, a context or a compartment",
                      "choose one of: " + ", ".join(x["id"] for x in _levels(cx)))
    level = level.strip().lower()
    if level == EVERYWHERE:
        return level
    if not cx.get(level) or cx.get(level).merged_into:
        raise KbError("validation", f"no context called {level!r}", "choose one of: " +
                      ", ".join(x["id"] for x in _levels(cx)))
    return cx.canonical(level)


def _when(when: dict) -> dict[str, list[str]]:
    from kb.services.sources import RULE_FIELDS
    out = {}
    for k, vs in (when or {}).items():
        if k not in RULE_FIELDS:
            raise KbError("validation", f"unknown condition {k!r}", "conditions: " + ", ".join(RULE_FIELDS))
        vs = [vs] if isinstance(vs, str) else list(vs or [])
        vs = [v.strip()[:200] for v in vs if isinstance(v, str) and v.strip()][:100]
        if vs:
            out[k] = vs
    if not out:
        raise KbError("validation", "a never-store rule needs at least one condition",
                      "e.g. channel #hr-private, or text 'medical leave'")
    return out


def list_rules(user_id: str) -> RulesOut:
    from kb.services.sources import RULE_FIELDS
    c = ctx(user_id)
    cx, n = contexts.load(c.kp), counts(c.kp)
    rules = load(c.kp).rules
    return RulesOut(rules=[RuleOut(**r.model_dump(), level_label=_label(cx, r.level),
                                   dropped=n.get(r.id, Count()).dropped, last_matched=n.get(r.id, Count()).last_matched)
                           for r in rules], levels=_levels(cx), fields=dict(RULE_FIELDS),
                    starters=[StarterOut(id=k, **v, on_at=[r.level for r in rules if r.starter == k])
                              for k, v in STARTERS.items()])


class TryOut(BaseModel):
    checked: int                                                # stored messages in the rule's level
    matched: int
    examples: list[dict] = Field(default_factory=list)          # up to 5: source_id, line, received_at
    note: str | None = None


def try_rule(user_id: str, level: str | None, when: dict) -> TryOut:
    """How many already-stored messages a rule would have caught, with a few examples. Reads only."""
    from kb.content import sources as src_mod
    c = ctx(user_id)
    cx = contexts.load(c.kp)
    r = NeverRule(id="try", name="try", level=_level(cx, level), when=_when(when), created_at="")
    checked, hits = 0, []
    for _, m in src_mod.iter_all(c.cp):
        if not applies(cx, r, cx.of_message(m.account, m.context)):
            continue
        checked += 1
        f = fields_of_raw(SimpleNamespace(text=m.text, author=m.author, participants=m.participants, labels=[],
                                          channel_name=None))
        if matches(r, f):
            hits.append((m, f))
    hits.sort(key=lambda x: x[0].received_at, reverse=True)
    examples = [{"source_id": m.id, "received_at": timeutil.iso(m.received_at),
                 "line": (f["subject"] or f["channel"] and f"#{f['channel']}" or m.text.split("\n", 1)[0])[:120]}
                for m, f in hits[:5]]
    note = "labels are not kept with stored messages, so a label condition cannot be tried here" \
        if "label" in r.when else None
    return TryOut(checked=checked, matched=len(hits), examples=examples, note=note)


def add_rule(user_id: str, name: str, level: str | None, when: dict, starter: str | None = None,
             created_by: str = "owner") -> RulesOut:
    c = ctx(user_id)
    cx = contexts.load(c.kp)
    if starter is not None and starter not in STARTERS:
        raise KbError("validation", f"no starter list called {starter!r}", "starter lists: " + ", ".join(STARTERS))
    r = NeverRule(id=uuid7(), name=name.strip(), level=_level(cx, level), when=_when(when), starter=starter,
                  created_at=timeutil.iso(timeutil.now_utc()), created_by=created_by)
    rules = load(c.kp)
    rules.rules.append(r)
    _save(c.kp, rules, f"never-store rule added: {r.name} ({r.level})")
    return list_rules(user_id)


def change_rule(user_id: str, rule_id: str, name: str | None = None, level: str | None = None,
                when: dict | None = None) -> RulesOut:
    c = ctx(user_id)
    cx = contexts.load(c.kp)
    rules = load(c.kp)
    r = next((x for x in rules.rules if x.id == rule_id), None)
    if r is None:
        raise not_found(f"never-store rule {rule_id}")
    if name is not None:
        if not name.strip():
            raise KbError("validation", "a rule needs a name")
        r.name = name.strip()[:80]
    if level is not None:
        r.level = _level(cx, level)
    if when is not None:
        r.when = _when(when)
    _save(c.kp, rules, f"never-store rule changed: {r.name} ({r.level})")
    return list_rules(user_id)


def remove_rule(user_id: str, rule_id: str) -> RulesOut:
    c = ctx(user_id)
    rules = load(c.kp)
    r = next((x for x in rules.rules if x.id == rule_id), None)
    if r is None:
        raise not_found(f"never-store rule {rule_id}")
    rules.rules = [x for x in rules.rules if x.id != rule_id]
    _save(c.kp, rules, f"never-store rule removed: {r.name} ({r.level})")
    return list_rules(user_id)


# ---------------------------------------------------------------- suggestions from AI apps (review items)
class SuggestOut(BaseModel):
    proposal_id: str
    summary: str
    already_suggested: bool = False
    note: str = "the owner accepts, edits or rejects it on the web (review list); nothing changes until then"


def describe(when: dict[str, list[str]]) -> str:
    """'channel #hr-private', 'text "medical leave" or "diagnosis"'."""
    def vals(vs):
        return " or ".join(f'"{v}"' if " " in v else v for v in vs)
    return ", ".join(f"{k} {vals(vs)}" for k, vs in when.items())


def suggestion_line(cx, t: dict) -> str:
    return f"suggested rule: never store {describe(t.get('when') or {})}, in {_label(cx, t.get('level', ''))}" + \
        (f" ({t['name']})" if t.get("name") else "")


def _reached_level(cx, level: str | None) -> str:
    """The level an app names: confirmed (never guessed), and inside the contexts its key reaches (D-057);
    everywhere only for a key that reaches every context."""
    lv = _level(cx, level)
    if lv == EVERYWHERE:
        if contexts.reach(cx) is not None:
            raise KbError("forbidden", "this app may not suggest a rule for everywhere: it uses only some contexts",
                          "suggest it for one of this app's contexts: " + ", ".join(
                              x["id"] for x in _levels(cx) if x["id"] != EVERYWHERE and contexts.reaches(cx, x["id"])))
        return lv
    contexts.check_named(cx, lv)
    return lv


def suggest(user_id: str, name: str, level: str | None, when: dict, reason: str | None = None,
            suggested_by: str = "an AI app") -> SuggestOut:
    from kb.schema.models import Proposal
    from kb.services import review
    c = ctx(user_id)
    cx = contexts.load(c.kp)
    t = {"name": name.strip()[:80], "level": _reached_level(cx, level), "when": _when(when),
         "reason": (reason or "").strip()[:500] or None, "suggested_by": suggested_by[:120]}
    for p in review._open_proposals(c):
        if p.kind == "never_store" and (p.target or {}).get("level") == t["level"] and \
                (p.target or {}).get("when") == t["when"]:
            return SuggestOut(proposal_id=p.id, summary=suggestion_line(cx, p.target), already_suggested=True)
    p = Proposal(id=uuid7(), kind="never_store", origin="user", source_ids=[], target=t,
                 created_at=timeutil.now_utc(), executor=suggested_by[:120])
    review.save_proposals(user_id, [p], by="user")                          # on the owner's behalf; the app is in executor
    return SuggestOut(proposal_id=p.id, summary=suggestion_line(cx, t))


def _open_suggestion(c, proposal_id: str):
    from kb.services import review
    p = review.load_proposal(c, proposal_id)
    if p.kind != "never_store":
        raise not_found(f"suggested never-store rule {proposal_id}")
    if p.status != "open":
        raise KbError("conflict", f"this suggestion is already {p.status}")
    return p


def accept(user_id: str, proposal_id: str, name: str | None = None, level: str | None = None,
           when: dict | None = None) -> RulesOut:
    """The owner accepts a suggestion, optionally changing its name, level or conditions: that confirms the rule and
    its level."""
    from kb.services import review
    c = ctx(user_id)
    p = _open_suggestion(c, proposal_id)
    t = p.target or {}
    out = add_rule(user_id, (name if name is not None else t.get("name")) or "suggested rule",
                   level if level is not None else t.get("level"), when if when is not None else t.get("when"),
                   created_by=f"suggested by {t.get('suggested_by') or 'an AI app'}, confirmed by the owner")
    rid = out.rules[-1].id
    review.save_proposals(user_id, [p.model_copy(update={
        "status": "confirmed", "decided_at": timeutil.now_utc(), "decided_by": "user",
        "edits": {k: v for k, v in (("name", name), ("level", level), ("when", when)) if v is not None} or None,
        "outcome": {"rule_id": rid}})], by="user")
    return out


def reject(user_id: str, proposal_id: str, reason: str | None = None) -> None:
    from kb.services import review
    c = ctx(user_id)
    p = _open_suggestion(c, proposal_id)
    review.save_proposals(user_id, [p.model_copy(update={
        "status": "rejected", "decided_at": timeutil.now_utc(), "decided_by": "user",
        "edits": {"reason": reason} if reason else None})], by="user")
