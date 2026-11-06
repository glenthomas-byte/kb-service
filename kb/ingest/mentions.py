"""Who or what is involved in an item (plan 3.2, D-020), found through the name index only — no AI, no scans.

From metadata: the author and participants (name, email or handle stored as an alias); an ambiguous name (two
people called Sam) records nothing. From text: every 1–6-word phrase and dotted identifier, exact name-index keys
only; each bucket file is read once per item, so the cost follows the item's length, not the store's size."""
import re

from kb.schema.models import Participant, SourceMention
from kb.store import names
from kb.store.layout import KnowledgePaths

_TOKEN = re.compile(r"[\w@][\w@.'’+-]*")
MIN_KEY = 3                   # skips "I", "me", "to"…
MAX_KEYS = 40_000
MAX_WORDS = 6                 # names like "Tuesday night basketball league" or "Acme vendor summit 2026"
PEOPLE = {"person"}


def _participant_keys(p: Participant) -> list[str]:
    keys = [x for x in (p.name, p.email, p.handle) if x]
    if p.handle and p.handle.startswith("@"):
        keys.append(p.handle[1:])
    return keys


def _any(e) -> bool:
    return True


def from_participants(kp: KnowledgePaths, author: Participant | None, participants: list[Participant],
                      split=(), allow=_any) -> tuple[list[SourceMention], list[str]]:
    """(mentions, notes). A participant counts only when its keys point to exactly one person (of those `allow`
    lets it be matched to: the message's context, D-044)."""
    people = [(author, "author")] if author else []
    people += [(p, "participant") for p in participants]
    found = names.lookup_many(kp, [k for p, _ in people for k in _participant_keys(p)], split)
    out, notes, seen = [], [], set()
    for p, how in people:
        ids = {e.id for k in _participant_keys(p) for e in found.get(names.name_key(k), [])
               if e.type in PEOPLE and allow(e)}
        if len(ids) == 1:
            eid = ids.pop()
            if eid not in seen:
                seen.add(eid)
                out.append(SourceMention(entity_id=eid, how=how))
        elif len(ids) > 1:
            notes.append(f"{p.name or p.email or p.handle}: {len(ids)} people match — not recorded")
    return out, notes


def phrases(text: str) -> list[str]:
    """1–MAX_WORDS-word phrases and dotted identifiers, as name-index keys (≥ MIN_KEY characters)."""
    toks = [re.sub(r"['’]s$", "", t).rstrip(".'’-") for t in _TOKEN.findall(text)]   # "Dev's" → "Dev"
    toks = [t for t in toks if t]
    keys: list[str] = []
    seen: set[str] = set()
    for n in range(1, MAX_WORDS + 1):
        for i in range(len(toks) - n + 1):
            k = names.name_key(" ".join(toks[i:i + n]))
            for v in ((k, k[1:]) if n == 1 and k.startswith("@") else (k,)):   # @dana → also dana
                if len(v) >= MIN_KEY and v not in seen:
                    seen.add(v)
                    keys.append(v)
                    if len(keys) >= MAX_KEYS:
                        return keys
    return keys


def from_text(kp: KnowledgePaths, text: str, split=(), skip: set[str] = frozenset(),
              allow=_any) -> list[SourceMention]:
    found = names.lookup_many(kp, phrases(text), split)
    out, seen = [], set(skip)
    for k in sorted(found, key=len, reverse=True):          # longest phrases first
        for e in found[k]:
            if e.id not in seen and allow(e):
                seen.add(e.id)
                out.append(SourceMention(entity_id=e.id, how="text"))
    return out
