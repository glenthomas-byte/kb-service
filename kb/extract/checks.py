"""Item-level checks on an extraction (plan 4.4, checks 2–9; check 1 rejects the whole result in extract.validate).
Code, not trust: each rule comes from a prototype finding or a D-030 decision. Items are dropped or fixed, never the
whole proposal, and every change is recorded as a CheckNote (shown in review and in the trace).

  2 evidence must be a quote from the message             (D-030 item 2)
  3 types normalized; unknown entity type → unclassified + suggested_type; unknown link type → held
  4 a link in the wrong direction is reversed; impossible → dropped
  5 new entities used by nothing are dropped                (prototype finding 3)
  6 an invalidation's evidence must name its fact           (prototype error 1)
  7 relative dates worked out by code; impossible dates dropped (D-030 item 3)
  8 hedged or uncertain facts become claims                 (D-030 item 4)
  9 the user added to encounters in their own notes         (prototype finding 5)
 10 people not named ("she", "unnamed woman") are not entries: dropped with their facts"""
import re
import unicodedata
from datetime import date

from rapidfuzz import fuzz

from kb.extract import dates
from kb.schema import registry
from kb.schema.models import CheckNote, Proposal

QUOTE_MIN = 85                      # fuzzy match for a quote broken across lines or with small differences
CLAIM_BELOW = 0.70                  # auto_confirm.review_below_confidence
HEDGES = ("i think", "i believe", "i guess", "i suppose", "maybe", "perhaps", "probably", "possibly", "might be",
          "may be", "not sure", "i'm not sure", "im not sure", "apparently", "supposedly", "rumor", "rumour",
          "could be", "seems", "seem to", "allegedly", "if i remember", "iirc", "i heard")


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKC", s).casefold()
    s = s.translate(str.maketrans({"’": "'", "‘": "'", "“": '"', "”": '"', "–": "-", "—": "-"}))
    return " ".join(s.split())


SELF_CONTAINED = ("statement", "definition", "description")   # details that are knowledge on their own

PRONOUNS = {"he", "she", "they", "him", "her", "them", "someone", "somebody", "anyone", "a friend", "a person",
            "a woman", "a man", "a guy", "a girl", "a colleague", "the user", "user", "me", "i"}
PLACEHOLDER = re.compile(
    r"^(an? )?(unnamed|unidentified|unknown|anonymous|unspecified|some)\b"     # "unnamed woman", "some guy"
    r"|\((['\"]?)(he|she|they|him|her|them)\3\)")                              # "woman ("she")"


def placeholder(name: str) -> bool:
    """A name that stands for someone not named (consistency test 2026-11-10: such entries differed every run)."""
    n = _norm(name).strip(" .\"'")
    return not n or n in PRONOUNS or bool(PLACEHOLDER.search(n))


def is_quote(evidence: str, text: str) -> bool:
    e, t = _norm(evidence).strip(" .\"'"), _norm(text)
    if not e:
        return False
    return e in t or (len(e) >= 12 and fuzz.partial_ratio(e, t) >= QUOTE_MIN)


def hedged(evidence: str, text: str) -> bool:
    """The quote, or the sentence it sits in, hedges."""
    e, t = _norm(evidence), _norm(text)
    i = t.find(e)
    sentence = e
    if i >= 0:
        start = max(t.rfind(".", 0, i), t.rfind("!", 0, i), t.rfind("?", 0, i), t.rfind("\n", 0, i)) + 1
        end_candidates = [x for x in (t.find(".", i + len(e)), t.find("\n", i + len(e))) if x >= 0]
        sentence = t[start:min(end_candidates) if end_candidates else len(t)]
    return any(re.search(rf"(^|\W){re.escape(h)}(\W|$)", sentence) for h in HEDGES)


STOP = {"the", "and", "of", "for", "inc", "llc", "ltd", "co", "company", "group", "team", "club", "a", "an"}
KIND_WORDS = {                      # words that talk about a kind of fact (besides its name and synonyms)
    "works_at": {"work", "works", "worked", "working", "job", "jobs", "employed", "employer", "hired", "quit", "left",
                 "joined", "fired", "laid", "role", "position"},
    "member_of": {"member", "members", "membership", "joined", "left", "quit", "plays", "played", "team", "club",
                  "league", "group"},
    "lives_in": {"live", "lives", "lived", "living", "moved", "move", "home", "house", "address"},
    "located_in": {"located", "location", "based", "moved", "office"},
    "related_to": {"son", "daughter", "wife", "husband", "partner", "brother", "sister", "mother", "father", "mom",
                   "dad", "child", "kid", "married", "divorced", "cousin", "aunt", "uncle", "family"},
}


def _names(ev: str, names: list[str], is_user: bool) -> bool:
    """The evidence names this entity: a significant word of its name or an alias (or I / me / my for the user)."""
    words = {re.sub(r"['’]s$", "", w) for w in re.findall(r"[\w@.'’-]+", ev)}      # "Priya's" names Priya
    if is_user and words & {"i", "me", "my", "i'm", "i've", "myself"}:
        return True
    for n in names:
        n = _norm(n)
        if n and re.search(rf"(^|\W){re.escape(n)}(\W|$)", ev):
            return True
        if any(w in words for w in n.split() if len(w) >= 3 and w not in STOP):
            return True
    return False


def _kind_words(ev: str, link_type: str, schema) -> bool:
    words = set(re.findall(r"[\w'-]+", ev))
    own = set(link_type.split("_")) - {"of", "at", "in", "to"}
    syn = {w for k, v in schema.synonyms.get("link_types", {}).items() if v == link_type for w in k.split("_")}
    return bool(words & (own | syn | KIND_WORDS.get(link_type, set())))


def run(p: Proposal, task_input: dict, schema: registry.MergedSchema) -> Proposal:
    """Return a checked copy of the proposal with notes."""
    p = p.model_copy(deep=True)
    notes: list[CheckNote] = list(p.notes)
    note = lambda item, rule, action, detail="": notes.append(CheckNote(item=item, rule=rule, action=action,
                                                                        detail=detail[:300]))
    src = task_input["source"]
    text = src["text"]
    ref = date.fromisoformat(src["reference_date"]["date"])
    cards = {c["id"]: c for c in task_input["candidates"]}
    me = task_input.get("me")
    if me:
        cards.setdefault(me["id"], {"id": me["id"], "type": "person", "name": me["name"], "aliases": [], "facts": []})

    # 3. entity types
    types: dict[str, str] = {}
    for pe in p.entities:
        if pe.resolution.decision == "match" and pe.resolution.matched_id in cards:
            types[pe.ref] = cards[pe.resolution.matched_id]["type"]
            continue
        t = registry.normalize_type(pe.type, schema)
        if t not in schema.entity_types or schema.entity_types[t].get("reserved"):
            note(f"entity {pe.ref}", "new_entity_type", "held",
                 f"type {pe.type!r} is not in the schema: kept as unclassified until the owner approves it")
            pe.attributes = {**pe.attributes, "suggested_type": pe.type}
            t = "unclassified"
            if f"new_entity_type:{pe.type}" not in p.flags:
                p.flags.append(f"new_entity_type:{pe.type}")
        elif t != pe.type:
            note(f"entity {pe.ref}", "type_synonym", "fixed", f"{pe.type} → {t}")
        pe.type = t
        types[pe.ref] = t
    type_of = lambda ref: types.get(ref) or cards.get(ref, {}).get("type")

    # 10. people not named are not entries: "unnamed woman ("she")" — dropped with their facts (a place, group or
    #     company only described, "a freight company", is kept: the prompt asks for it so the fact can be dated)
    gone = {pe.ref for pe in p.entities
            if pe.resolution.decision != "match" and types.get(pe.ref) in ("person", "unclassified") and placeholder(pe.name)}
    if gone:
        for pe in p.entities:
            if pe.ref in gone:
                note(f"entity {pe.ref}", "placeholder", "dropped",
                     f"{pe.name!r} names no one in particular: not stored, nor its facts")
        p.entities = [pe for pe in p.entities if pe.ref not in gone]
        for i, pl in enumerate(p.links):
            if pl.from_ref in gone or pl.to_ref in gone:
                note(f"link {i} ({pl.type})", "placeholder", "dropped", "one end names no one in particular")
        p.links = [pl for pl in p.links if pl.from_ref not in gone and pl.to_ref not in gone]
        for x in [*p.proposed_events, *p.proposed_series]:
            x.participants = [r for r in x.participants if r not in gone]
            if x.context_ref in gone:
                x.context_ref = None
            if x.place_ref in gone:
                x.place_ref = None

    # 2–4, 7, 8. links
    kept = []
    for i, pl in enumerate(p.links):
        item = f"link {i} ({pl.type})"
        if not is_quote(pl.evidence, text):
            note(item, "evidence_not_in_message", "dropped", f"quote not found: {pl.evidence[:80]!r}")
            continue
        lt = registry.normalize_type(pl.type, schema, "link_types")
        if lt not in schema.link_types:
            pl.hold = "new_link_type"
            note(item, "new_link_type", "held", f"relation {pl.type!r} is not in the schema; waits with a schema "
                                                f"proposal")
            if f"new_link_type:{pl.type}" not in p.flags:
                p.flags.append(f"new_link_type:{pl.type}")
        else:
            if lt != pl.type:
                note(item, "type_synonym", "fixed", f"{pl.type} → {lt}")
            pl.type = lt
            d = schema.link_types[lt]
            fa, ta = type_of(pl.from_ref), type_of(pl.to_ref)
            ok_end = lambda t_, side: t_ in d.get(side, []) or "*" in d.get(side, [])
            fits = lambda a, b: (a == "unclassified" or ok_end(a, "from")) and (b == "unclassified" or ok_end(b, "to"))
            if fits(fa, ta) and ((fa == "unclassified" and "*" not in d.get("from", [])) or
                                 (ta == "unclassified" and "*" not in d.get("to", []))):
                pl.hold = "unclassified_endpoint"     # only general relations may touch an unclassified entry
                note(item, "unclassified_endpoint", "held",
                     f"{lt} needs the new type approved first; it is tried again then")
            elif not fits(fa, ta):
                if fits(ta, fa):
                    pl.from_ref, pl.to_ref = pl.to_ref, pl.from_ref
                    note(item, "direction", "fixed", f"{lt} goes {d.get('from')} → {d.get('to')}: reversed")
                else:
                    bad = [(side, t_) for side, t_ in (("from", fa), ("to", ta))
                           if t_ != "unclassified" and not ok_end(t_, side)]
                    if len(bad) == 1 and bad[0][1] in schema.entity_types:   # only a widening is missing
                        pl.hold = "endpoint_not_allowed"
                        note(item, "endpoint_not_allowed", "held", f"{lt} does not allow {bad[0][1]} at its "
                                                                   f"{bad[0][0]} end; waits for the owner to widen it")
                    else:
                        note(item, "direction", "dropped", f"{lt} cannot link {fa} to {ta}")
                        continue
        # 7. dates
        resolved = dates.resolve(pl.when_text, ref)
        field = "valid_to" if pl.valid_to and not pl.valid_from else "valid_from"
        if resolved and dates.month_only(pl.when_text) and (getattr(pl, field) or "")[5:7] == resolved[5:7]:
            resolved = None                   # "in July" past or future: the AI sees the tense, keep its year
        if resolved:
            if getattr(pl, field) != resolved:
                note(item, "relative_date", "fixed",
                     f"{pl.when_text!r} from {ref.strftime('%A')} {ref}: {getattr(pl, field)} → {resolved}")
            setattr(pl, field, resolved)
        for field in ("valid_from", "valid_to"):
            v = getattr(pl, field)
            if v and not dates.valid_partial(v):
                note(item, "bad_date", "fixed", f"{field} {v} is not a real date: removed")
                setattr(pl, field, None)
        if pl.valid_from and pl.valid_to and dates.valid_partial(pl.valid_from) and \
                pl.valid_to < pl.valid_from[:len(pl.valid_to)]:
            note(item, "dates_reversed", "fixed", f"ends ({pl.valid_to}) before it starts ({pl.valid_from}): both removed")
            pl.valid_from = pl.valid_to = None
        # ended at an unknown date ("my old job at …") → ended by the message date (D-033 item 3)
        if pl.ended_unknown and not pl.valid_to:
            pl.ended_by = ref.isoformat()
            note(item, "ended_by", "fixed", f"over, end not given: ended by {pl.ended_by}")
        # 8. hedges and low confidence → claim
        pl.confidence = min(max(pl.confidence, 0.0), 1.0)
        if hedged(pl.evidence, text) and pl.confidence >= CLAIM_BELOW:
            note(item, "hedged", "fixed", f"confidence {pl.confidence} → 0.69: the message hedges")
            pl.confidence = 0.69
        if pl.confidence < CLAIM_BELOW:
            pl.claim = True
            note(item, "uncertain", "claim", f"confidence {pl.confidence}: stored as an unconfirmed claim")
        kept.append(pl)
    p.links = kept

    # 6. invalidations must name their fact: both ends, or one end and words about that kind of fact
    facts: dict[str, tuple] = {}
    for c in task_input["candidates"]:              # the card of the fact's from-end, when it is there (note 20)
        for f in c["facts"]:
            if f["link_id"] not in facts or f["from"] == c["name"]:
                facts[f["link_id"]] = (c, f)
    keep_inv = []
    for i, inv in enumerate(p.invalidations):
        item = f"invalidation {i} ({inv.action})"
        if not is_quote(inv.reason, text):
            note(item, "evidence_not_in_message", "dropped", f"quote not found: {inv.reason[:80]!r}")
            continue
        card, f = facts[inv.link_id]
        ev = _norm(inv.reason)
        card_is_from = f["from"] == card["name"]
        from_names = [card["name"], *card.get("aliases", [])] if card_is_from else [f["from"]]
        to_names = [f["to"]] if card_is_from else [card["name"], *card.get("aliases", [])]
        is_me = lambda names: me is not None and me["name"] in names
        a = _names(ev, from_names, is_me(from_names))
        b = _names(ev, to_names, is_me(to_names))
        kind = _kind_words(ev, f["type"], schema)
        replaced = inv.action == "close" and card_is_from and a and any(
            l.type == f["type"] and l.from_ref == card["id"] for l in p.links)     # a new job replaces the old one
        if replaced and not (b or kind):
            note(item, "replacement", "noted", f"{f['type']} replaced by a new {f['type']} in this message")
        if not ((a and b) or ((a or b) and kind) or replaced):
            note(item, "invalidation_unrelated", "dropped",
                 f"evidence {inv.reason[:80]!r} does not name the fact it would end: {f['from']} {f['type']} {f['to']}")
            continue
        if inv.action == "close" and isinstance(inv.at, str) and not dates.valid_partial(inv.at):
            inv.at = src["reference_date"]["date"]
            note(item, "bad_date", "fixed", "end date was not a real date: the message date is used")
        keep_inv.append(inv)
    p.invalidations = keep_inv

    # 9. events: dates, and the user in their own notes
    own_note = src["channel"] == "chat" and not src.get("author")
    keep_ev = []
    for i, ev in enumerate(p.proposed_events):
        resolved = dates.resolve(ev.when_text, ref)
        if resolved and resolved != ev.occurred_on:
            note(f"event {i}", "relative_date", "fixed", f"{ev.when_text!r}: {ev.occurred_on} → {resolved}")
            ev.occurred_on = resolved
        if not dates.valid_partial(ev.occurred_on):
            note(f"event {i}", "bad_date", "dropped", f"{ev.occurred_on} is not a real date")
            continue
        if own_note and me and me["id"] not in ev.participants:
            ev.participants = [me["id"], *ev.participants]
            note(f"event {i}", "user_missing", "fixed", "the user's own note: the user added to the encounter")
        kind = registry.event_kind(ev.kind, schema)               # Phase 7: kinds from the schema (D-033 item 4)
        if kind is None:
            ev.suggested_kind, ev.kind = ev.kind, "other"
            note(f"event {i}", "new_event_kind", "held", f"kind {ev.suggested_kind!r} is not in the schema: kept as "
                                                         "other until the owner approves it")
            if f"new_event_kind:{ev.suggested_kind}" not in p.flags:
                p.flags.append(f"new_event_kind:{ev.suggested_kind}")
        elif kind != ev.kind:
            ev.kind = kind
        if ev.status != "cancelled" and (dates.date_start(ev.occurred_on) or ref) > ref:
            if ev.status != "planned":
                note(f"event {i}", "future_event", "fixed", f"{ev.occurred_on} is after the message date: planned")
            ev.status = "planned"                                 # D-033 item 1
        if ev.ends_on and not dates.valid_partial(ev.ends_on):
            ev.ends_on = None
        if ev.at and not re.fullmatch(r"\d{2}:\d{2}", ev.at):
            ev.at = None
        keep_ev.append(ev)
    p.proposed_events = keep_ev

    # 9b. schedules: a real rule, a quote, an approved kind, a start worked out by code (Phase 7.3)
    from kb.timeline import rules as rules_mod
    keep_s = []
    for i, s in enumerate(p.proposed_series):
        item = f"schedule {i} ({s.title})"
        if not is_quote(s.evidence, text):
            note(item, "evidence_not_in_message", "dropped", f"quote not found: {s.evidence[:80]!r}")
            continue
        try:
            s.rule = rules_mod.parse(s.rule).text()
        except rules_mod.RuleError as e:
            note(item, "bad_rule", "dropped", str(e)[:200])
            continue
        s.kind = registry.event_kind(s.kind, schema) or "other"
        resolved = dates.resolve(s.when_text, ref)
        if resolved:
            s.valid_from = resolved
        if s.valid_from and not dates.valid_partial(s.valid_from):
            s.valid_from = None
        keep_s.append(s)
    p.proposed_series = keep_s

    # 2a. typed details must fit their type (samples run 2: event.date "2025 (summer)" broke storing)
    for pe in p.entities:
        types_ = schema.entity_types.get(type_of(pe.ref) or pe.type, {}).get("attributes", {})
        for k, v in list(pe.attributes.items()):
            at = types_.get(k)
            if not at or k == "suggested_type":
                continue
            try:
                pe.attributes[k] = registry._coerce(v, at, f"{pe.name}.{k}")
            except registry.SchemaError:
                m = re.search(r"\d{4}(-\d{2}(-\d{2})?)?", str(v)) if at == "partial_date" else None
                if m and dates.valid_partial(m.group(0)):
                    pe.attributes[k] = m.group(0)
                    note(f"entity {pe.ref}", "bad_value", "fixed", f"{k} {v!r} is not a {at}: kept {m.group(0)}")
                else:
                    del pe.attributes[k]
                    note(f"entity {pe.ref}", "bad_value", "dropped", f"{k} {v!r} is not a {at}")

    # 2b. details need a quote too (owner, Phase 4 step 7): without one found in the message they become claims
    for pe in p.entities:
        for k in pe.attributes:
            if k == "suggested_type":
                continue
            q = pe.attribute_evidence.get(k)
            if not q or not is_quote(q, text):
                pe.claim_attributes.append(k)
                note(f"entity {pe.ref}", "detail_without_quote", "claim",
                     f"{k}: {'no quote given' if not q else 'quote not found: ' + repr(q[:60])} — stored as a claim")
            elif hedged(q, text):
                pe.claim_attributes.append(k)
                note(f"entity {pe.ref}", "hedged", "claim", f"{k}: the message hedges — stored as a claim")

    # 5. entities used by nothing
    used = {r for l in p.links for r in (l.from_ref, l.to_ref)} | \
        {r for ev in p.proposed_events for r in [*ev.participants, ev.context_ref, ev.place_ref] if r} | \
        {r for s in p.proposed_series for r in [*s.participants, s.context_ref, s.place_ref] if r}
    keep_ent = []
    for pe in p.entities:
        if pe.ref in used:
            keep_ent.append(pe)
        elif pe.resolution.decision == "match" and (pe.attributes or pe.aliases):
            keep_ent.append(pe)                                    # a detail about someone known
        elif any(k in (pe.attributes or {}) for k in SELF_CONTAINED):
            keep_ent.append(pe)            # a rule / metric carries its knowledge in its statement (Phase 9 finding)
        elif registry.normalize_type(pe.type, schema) in registry.BUSINESS_TYPES and \
                any(k != "suggested_type" and k not in pe.claim_attributes for k in pe.attributes):
            keep_ent.append(pe)            # a table / column … explained in a thread, with a quoted detail (D-036 5)
        elif pe.resolution.decision != "match":
            note(f"entity {pe.ref}", "unused_entity", "dropped", f"{pe.name!r} is used by no fact or event")
    p.entities = keep_ent
    p.notes = notes
    if p.links:
        p.confidence = min(l.confidence for l in p.links)
    return p
