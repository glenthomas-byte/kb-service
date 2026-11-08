"""The remembered context of a conversation (D-046 item 8, the owner's rules). A question is searched in one context
only on the owner's word or on what this conversation has shown; otherwise everywhere.

  - the owner names a context ("at Acme", "personal only") → searched there, and remembered;
    "everything" (constraints.context "all") → searched everywhere, nothing remembered
  - a context is remembered and the question names someone or something not in it (only elsewhere) → the
    question outranks it: searched everywhere and the remembered context is cleared
  - nothing remembered → searched everywhere; when the answers to two questions in a row come from one context,
    that context is remembered
  - searched in one context and nothing found there → the other contexts too, said so (the remembered context
    stays)

Nothing is stored here: the memory comes back with every answer's material and the asking client passes it,
unchanged, with the next question of the same conversation (later: learn the owner's device, time of day and
network, D-046 item 8)."""
from collections import Counter

from pydantic import BaseModel, Field

ALL = "all"                   # constraints.context: the owner asked to search everything
STREAK = 2                    # answers in a row from one context before it is remembered
SHARE = 0.75                  # an answer "comes from" a context when this share of its items do


class ContextMemory(BaseModel):
    """Pass back unchanged with the next question of the conversation."""
    context: str | None = Field(None, max_length=40)              # remembered
    set_by: str | None = Field(None, pattern="^(owner|answers)$")
    came_from: str | None = Field(None, max_length=40)            # the last answer's context, while none is remembered
    in_a_row: int = Field(0, ge=0, le=STREAK)


def remember(mem: ContextMemory, context: str | None, by: str | None) -> None:
    mem.context, mem.set_by, mem.came_from, mem.in_a_row = context, by, None, 0


def came_from(items: list[str]) -> str | None:
    """The context an answer came from: the one most of its items (passages, the things meant) are in."""
    if not items:
        return None
    k, n = Counter(items).most_common(1)[0]
    return k if n >= SHARE * len(items) else None


def count_answer(mem: ContextMemory, k: str | None) -> bool:
    """Nothing remembered: one more answer from context k. True when k is now remembered."""
    if k is None:
        mem.came_from, mem.in_a_row = None, 0
        return False
    mem.in_a_row = mem.in_a_row + 1 if k == mem.came_from else 1
    mem.came_from = k
    if mem.in_a_row >= STREAK:
        remember(mem, k, "answers")
        return True
    return False
