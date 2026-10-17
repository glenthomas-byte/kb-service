"""Expectations — the gold set (plan 9.1, D-035): what "right" looks like for a set of sample messages, questions,
timeline and correction cases, written by hand as YAML and checked by code.

Entries and facts are named, never given by id, so a set survives a replay or a rebuild:

  entries      "person: Priya Raman"          type (or * / a|b) and a name; "~text" = the name contains text;
                                              "*" (in facts) = any entry
  facts        "Priya Raman -works_at-> Acme | ended, to 2026-11, role~vendor"
               relation may be * or a|b; after "|": current · ended · retracted · claim · any (default: stored and
               not withdrawn), "from <date>" / "to <date>" (prefix match), "<attribute>~<text>" ("*~text": any attribute), "either" (either
               direction — family relations are stored both ways)
  details      "Leo ~ peanut" (anywhere on the entry) or "Dev.handedness ~ left" (that detail)
  says         "business_rule: order date & delivery|fulfil"   some entry of that type mentions every &-part
                                              (each "a|b" = either) in its name, aliases, details or claims
  same         [[Lena, Lena Park]]            one entry answers to both names
  different    [[Sam Okafor, Sam Patel]]      two separate entries
  asks_same    [[Dev, Devin]]                 kept apart, but the owner is asked whether they are the same
  waits        "Theo -*-> Austin"             withdrawing this fact waits for the owner (D-030 item 9, D-015), or
                                              the owner has already approved it
  events       "2026-08-11 * with Dev, Marcus | happened"   date prefix, kind (or *), people, optional status
  nothing      true                           the message stores nothing

Questions give the breakdown (as a client AI would), the points the answer must make (`must_say`, each item
"a|b" = either) and must not make, and facts or messages it must cite. Corrections give the owner's words and the
operations (ids written as "@Name", "@fact <fact pattern>" for a fact, "@from <fact pattern>" for the entry a
fact starts from — when a name alone is ambiguous — and "@event <date> <kind>"), then what must hold.

The `me` name means the owner's own entry."""
import re
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field, field_validator, model_validator

STATUSES = {"current", "ended", "retracted", "claim", "any"}
_FACT = re.compile(r"^\s*(?P<frm>[^|]+?)\s+-(?P<rel>[\w*|]+)->\s+(?P<to>[^|]+?)\s*(?:\|\s*(?P<q>.*))?$")
_DATE = re.compile(r"^\d{4}(-\d{2}(-\d{2})?)?$")
_EVENT = re.compile(r"^\s*(?P<date>\d{4}(?:-\d{2}(?:-\d{2})?)?)\s+(?P<kind>[\w*|]+)\s+with\s+(?P<who>[^|]+?)"
                    r"\s*(?:\|\s*(?P<status>\w+))?\s*$")


class ExpectationError(ValueError):
    pass


class Name(BaseModel):
    text: str
    contains: bool = False

    @classmethod
    def parse(cls, s: str) -> "Name":
        s = s.strip()
        if not s or s == "~":
            raise ExpectationError("empty name")
        return cls(text=s[1:].strip(), contains=True) if s.startswith("~") else cls(text=s)

    def __str__(self) -> str:
        return ("~" if self.contains else "") + self.text


class FactPattern(BaseModel):
    frm: Name
    rel: list[str]                       # ["*"] = any relation
    to: Name
    status: str = "stored"               # stored (not withdrawn) | current | ended | retracted | claim | any
    valid_from: str | None = None
    valid_to: str | None = None
    attrs: dict[str, str] = Field(default_factory=dict)
    either: bool = False
    text: str = ""

    @classmethod
    def parse(cls, s: str) -> "FactPattern":
        m = _FACT.match(s)
        if not m:
            raise ExpectationError(f"not a fact: {s!r} (write: From -relation-> To | qualifiers)")
        out = cls(frm=Name.parse(m["frm"]), rel=m["rel"].split("|"), to=Name.parse(m["to"]), text=s.strip())
        for q in [x.strip() for x in (m["q"] or "").split(",") if x.strip()]:
            if q in STATUSES:
                out.status = q
            elif q == "either":
                out.either = True
            elif q.startswith(("from ", "to ")):
                k, _, d = q.partition(" ")
                if not _DATE.match(d.strip()):
                    raise ExpectationError(f"{s!r}: {d!r} is not a date")
                setattr(out, "valid_from" if k == "from" else "valid_to", d.strip())
            elif "~" in q:
                k, _, v = q.partition("~")
                out.attrs[k.strip()] = v.strip()
            else:
                raise ExpectationError(f"{s!r}: unknown qualifier {q!r}")
        return out


class EntryPattern(BaseModel):
    types: list[str]
    name: Name

    @classmethod
    def parse(cls, s: str) -> "EntryPattern":
        t, sep, n = s.partition(":")
        if not sep:
            raise ExpectationError(f"not an entry: {s!r} (write: type: Name)")
        return cls(types=t.strip().split("|"), name=Name.parse(n))


class DetailPattern(BaseModel):
    entry: Name
    key: str | None                      # None = anywhere on the entry
    text: str

    @classmethod
    def parse(cls, s: str) -> "DetailPattern":
        left, sep, v = s.partition(" ~ ")
        if not sep or not v.strip():
            raise ExpectationError(f"not a detail: {s!r} (write: Name ~ text, or Name.key ~ text)")
        left = left.strip()
        name, key = left, None
        if "." in left and not left.startswith("~"):
            name, _, key = left.rpartition(".")
        return cls(entry=Name.parse(name), key=key, text=v.strip())


class EventPattern(BaseModel):
    date: str
    kinds: list[str]
    who: list[Name]
    status: str | None = None

    @classmethod
    def parse(cls, s: str) -> "EventPattern":
        m = _EVENT.match(s)
        if not m:
            raise ExpectationError(f"not an event: {s!r} (write: 2026-08-11 kind with A, B | status)")
        return cls(date=m["date"], kinds=m["kind"].split("|"), who=[Name.parse(x) for x in m["who"].split(",")],
                   status=m["status"])


class SaysPattern(BaseModel):
    types: list[str]
    parts: list[list[str]]               # all parts, each one of its alternatives
    text: str = ""

    @classmethod
    def parse(cls, s: str) -> "SaysPattern":
        t, sep, rest = s.partition(":")
        parts = [[a.strip() for a in p.split("|") if a.strip()] for p in rest.split("&")]
        if not sep or not all(parts):
            raise ExpectationError(f"not a 'says' check: {s!r} (write: type: words & more words|or these)")
        return cls(types=t.strip().split("|"), parts=parts, text=s.strip())


class Checks(BaseModel):
    """What must hold (after the messages, or after a correction)."""
    entries: list[EntryPattern] = Field(default_factory=list)
    no_entries: list[EntryPattern] = Field(default_factory=list)
    facts: list[FactPattern] = Field(default_factory=list)
    no_facts: list[FactPattern] = Field(default_factory=list)
    waits: list[FactPattern] = Field(default_factory=list)
    details: list[DetailPattern] = Field(default_factory=list)
    no_details: list[DetailPattern] = Field(default_factory=list)
    says: list[SaysPattern] = Field(default_factory=list)
    same: list[tuple[Name, Name]] = Field(default_factory=list)
    different: list[tuple[Name, Name]] = Field(default_factory=list)
    asks_same: list[tuple[Name, Name]] = Field(default_factory=list)
    events: list[EventPattern] = Field(default_factory=list)
    nothing: bool = False
    note: str | None = None

    @model_validator(mode="before")
    @classmethod
    def _parse(cls, d: Any) -> Any:
        if not isinstance(d, dict):
            return d
        conv = {"entries": EntryPattern, "no_entries": EntryPattern, "facts": FactPattern, "no_facts": FactPattern,
                "waits": FactPattern,
                "details": DetailPattern, "no_details": DetailPattern, "events": EventPattern, "says": SaysPattern}
        out = dict(d)
        for k, model in conv.items():
            out[k] = [model.parse(x) if isinstance(x, str) else x for x in d.get(k) or []]
        for k in ("same", "different", "asks_same"):
            pairs = d.get(k) or []
            for p in pairs:
                if not (isinstance(p, (list, tuple)) and len(p) == 2):
                    raise ExpectationError(f"{k}: each item is a pair of names, got {p!r}")
            out[k] = [(Name.parse(a), Name.parse(b)) if isinstance(a, str) else (a, b) for a, b in pairs]
        return out

    def count(self) -> int:
        return (len(self.entries) + len(self.no_entries) + len(self.facts) + len(self.no_facts) + len(self.waits)
                + len(self.details)
                + len(self.no_details) + len(self.says) + len(self.same) + len(self.different) + len(self.asks_same)
                + len(self.events) + int(self.nothing))


class Question(BaseModel):
    id: str
    domain: Literal["personal", "business"]
    plan: dict[str, Any]                 # the breakdown, as query_schema describes it
    must_say: list[str] = Field(default_factory=list)       # each "a|b" = either
    must_not_say: list[str] = Field(default_factory=list)
    must_cite: list[str] = Field(default_factory=list)      # fact patterns, or "message <external id>"
    by_hand: bool = False                                   # D-035 item 4: cannot be checked by code
    note: str | None = None

    @field_validator("must_cite")
    @classmethod
    def _cites(cls, v: list[str]) -> list[str]:
        for c in v:
            if not c.startswith("message "):
                FactPattern.parse(c)
        return v

    @property
    def question(self) -> str:
        return self.plan.get("question", "")


class Correction(BaseModel):
    id: str
    domain: Literal["personal", "business"]
    ask_first: str | None = None         # id of a question asked before the owner speaks (gives an answer_id)
    owner_said: str
    operations: list[dict[str, Any]]     # correction_schema operations, ids written as @refs
    then: Checks = Field(default_factory=Checks)
    ask_after: list[str] = Field(default_factory=list)      # question ids asked again afterwards
    note: str | None = None


class ExpectationSet(BaseModel):
    set: str
    domain: Literal["personal", "business"] | None = None   # default for the cases
    messages_file: str                   # relative to the set file (a file of notes, or a folder of threads)
    as_of: str                           # the day the set was written for: runs use it as "today"
    owner: str = "Me"                    # the owner's own entry (alias "me") in a run's scratch user
    vocabulary: dict[str, list[str]] = Field(default_factory=dict)   # types/relations approved during the set
    messages: dict[str, Checks] = Field(default_factory=dict)        # external id → checks after all messages
    questions: list[Question] = Field(default_factory=list)
    corrections: list[Correction] = Field(default_factory=list)
    path: Path | None = None

    def count(self) -> dict[str, int]:
        return {"message_checks": sum(c.count() for c in self.messages.values()), "questions": len(self.questions),
                "corrections": len(self.corrections)}


_REF = re.compile(r"^@(fact|from|event)?\s*(.+)$")


def refs_in(obj: Any) -> list[str]:
    """Every "@..." reference inside correction operations."""
    if isinstance(obj, str):
        return [obj] if obj.startswith("@") else []
    if isinstance(obj, dict):
        return [r for v in obj.values() for r in refs_in(v)]
    if isinstance(obj, list):
        return [r for v in obj for r in refs_in(v)]
    return []


def _check_vocabulary(s: ExpectationSet) -> list[str]:
    from kb.retrieve import query_plan as qp
    from kb.schema import registry
    schema = registry.merge(registry.load_base(), registry.Schema(version="0"))
    types = set(schema.entity_types) | set(s.vocabulary.get("entity_types", []))
    rels = set(schema.link_types) | set(s.vocabulary.get("link_types", []))
    problems = []

    def rel_ok(f: FactPattern, where: str):
        for r in f.rel:
            if r != "*" and r not in rels:
                problems.append(f"{where}: unknown relation {r!r} in {f.text!r}")

    def checks(c: Checks, where: str):
        for e in [*c.entries, *c.no_entries, *c.says]:
            for t in e.types:
                if t != "*" and t not in types:
                    problems.append(f"{where}: unknown type {t!r}")
        for f in [*c.facts, *c.no_facts, *c.waits]:
            rel_ok(f, where)

    for mid, c in s.messages.items():
        checks(c, f"message {mid}")
    ids = [q.id for q in s.questions] + [c.id for c in s.corrections]
    for dup in {i for i in ids if ids.count(i) > 1}:
        problems.append(f"id {dup} is used twice")
    qids = {q.id for q in s.questions}
    for q in s.questions:
        try:
            problems += [f"question {q.id}: {w}" for w in qp.normalize(q.plan, schema)[1]]
        except Exception as e:
            problems.append(f"question {q.id}: the breakdown does not fit: {str(e).splitlines()[0]}")
        for c in q.must_cite:
            if not c.startswith("message "):
                rel_ok(FactPattern.parse(c), f"question {q.id}")
    for c in s.corrections:
        checks(c.then, f"correction {c.id}")
        for r in refs_in(c.operations):
            m = _REF.match(r)
            if m and m[1] in ("fact", "from"):
                rel_ok(FactPattern.parse(m[2]), f"correction {c.id}")
        for q in [c.ask_first, *c.ask_after]:
            if q and q not in qids:
                problems.append(f"correction {c.id}: no question {q!r}")
    return problems


def load(path: str | Path) -> ExpectationSet:
    """Read and check a set; raises ExpectationError listing every problem found."""
    p = Path(path)
    try:
        raw = yaml.safe_load(p.read_text())
    except yaml.YAMLError as e:
        raise ExpectationError(f"{p}: not valid YAML: {e}") from None
    if not isinstance(raw, dict):
        raise ExpectationError(f"{p}: expected a mapping at the top")
    for q in raw.get("questions") or []:
        q.setdefault("domain", raw.get("domain"))
    for c in raw.get("corrections") or []:
        c.setdefault("domain", raw.get("domain"))
    if isinstance(raw.get("messages"), str):               # message checks kept in their own file
        mp = p.parent / raw["messages"]
        if not mp.exists():
            raise ExpectationError(f"{p}: messages checks file {raw['messages']} not found")
        raw["messages"] = yaml.safe_load(mp.read_text()) or {}
    raw["messages"] = {str(k): (v or {}) for k, v in (raw.get("messages") or {}).items()}
    try:
        s = ExpectationSet.model_validate({**raw, "path": p})
    except ExpectationError:
        raise
    except Exception as e:                        # pydantic wraps parse errors: show the first line of each
        raise ExpectationError(f"{p}: {e}") from None
    if not (p.parent / s.messages_file).exists():
        raise ExpectationError(f"{p}: messages file {s.messages_file} not found")
    from kb.quality import samples
    titles = {i["title"] for i in samples.load(p.parent / s.messages_file)}
    problems = [f"message {k!r} is not among the messages in {s.messages_file}" for k in s.messages if k not in titles]
    problems += _check_vocabulary(s)
    if problems:
        raise ExpectationError(f"{p}: " + "; ".join(problems))
    return s
