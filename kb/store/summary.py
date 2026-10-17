"""Entity summaries from a template (plan 4.7, D-030 item 7). Applied by commit to every entity a change touches
when the commit set asks for it (`refresh_summaries`): the type, a few key details and the most important
current facts — no AI, always in step with the facts. Used for search labels (name index) and as the card the AI
sees. An AI-written summary is a later option (server executor, Phase 12).

  "Person. job: nurse. works at Rail Company; daughter: Maya (unconfirmed); member of Tuesday league (scorekeeper)."
"""
from kb import timeutil
from kb.schema.models import Entity, Link, Status
from kb.store import links as links_mod

MAX_FACTS = 6
MAX_CHARS = 300
KEY_ATTRIBUTES = ("job", "title", "role", "city", "industry", "definition", "statement", "schedule", "database",
                  "grain", "date", "location", "unit")
TYPE_ORDER = ("related_to", "works_at", "member_of", "lives_in", "located_in", "owns", "part_of")


def _phrase(l: Link, e: Entity, names: dict[str, str]) -> str:
    out = l.from_id == e.id
    other = names.get(l.to_id if out else l.from_id, "?")
    rel = l.attributes.get("relation")
    if l.type == "related_to" and rel and out:
        text = f"{rel}: {other}"
    elif out:
        text = f"{l.type.replace('_', ' ')} {other}"
    else:
        text = f"{other} {l.type.replace('_', ' ')} this"
    extra = [str(v) for k, v in sorted(l.attributes.items()) if k != "relation"]
    if extra:
        text += f" ({', '.join(extra)})"
    if l.valid_from and timeutil.period_start(l.valid_from) > timeutil.now_utc().date():
        text += f" from {l.valid_from}"
    if l.valid_to:
        text += f" until {l.valid_to}"
    if l.status == Status.proposed:
        text += " (unconfirmed)"
    return text


def render(e: Entity, names: dict[str, str]) -> str:
    parts = [e.type.replace("_", " ").capitalize() + "."]
    attrs = {**e.free_attributes, **e.attributes}
    order = [k for k in KEY_ATTRIBUTES if k in attrs] + sorted(k for k in attrs if k not in KEY_ATTRIBUTES)
    details = [f"{k.replace('_', ' ')}: {attrs[k]}" for k in order
               if not str(k).startswith("_") and k != "suggested_type" and attrs[k] not in (None, "")][:3]
    if details:
        parts.append("; ".join(details) + ".")
    today = timeutil.now_utc().date()
    current = [l for l in e.links if l.status != Status.retracted
               and (not l.valid_to or timeutil.period_start(l.valid_to) > today)       # ends later: still current
               and (not l.ended_by or timeutil.period_start(l.ended_by) > today)
               and (links_mod.is_current(l) or l.valid_from or l.valid_to)]
    current.sort(key=lambda l: (l.status == Status.proposed, TYPE_ORDER.index(l.type) if l.type in TYPE_ORDER
                                else len(TYPE_ORDER), l.type, names.get(l.to_id, ""), l.id))
    facts = [_phrase(l, e, names) for l in current[:MAX_FACTS]]
    if facts:
        more = len(current) - len(facts)
        parts.append("; ".join(facts) + (f"; and {more} more" if more > 0 else "") + ".")
    return " ".join(parts)[:MAX_CHARS]
