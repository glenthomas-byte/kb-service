"""The one ingest path (plan 3.2): capture, ingest_batch and connectors all come through here.

For each item: dedupe (external id, then content hash, also within the batch) → its context, from the account it
came through (D-044; a first-seen account gets a context of its own) → who is involved (name index only, entries of
the same context)
→ written to content/inbox in one content commit, which also indexes it (3.3) → triage task(s) (3.4): handed back
to the caller when a person typed it (interactive), otherwise left waiting in the queue."""
from pydantic import BaseModel, Field

from kb import contexts, timeutil, trace
from kb.content import sources as src_mod
from kb.content.store import ContentCommitSet, commit_content
from kb.ids import uuid7
from kb.ingest import mentions as mentions_mod
from kb.ingest import scrub
from kb.ingest import triage
from kb.ingest.raw import RawItem
from kb.schema.models import Source
from kb.services.context import ctx, embedder
from kb.services import never_store
from kb.services.errors import KbError
from kb.services.tasks import HOW_TO
from kb.tasks.models import LLMTask

MAX_BATCH = 500


class IngestItemOut(BaseModel):
    source_id: str
    duplicate: bool = False
    tier: str                                               # inbox, or "not_stored" (a never-store rule, D-059)
    mentions: int = 0
    secrets_removed: int = 0                                # D-058: secrets removed from it before saving
    not_stored_by: str | None = None                        # D-059: the never-store rule that dropped it


class IngestOut(BaseModel):
    items: list[IngestItemOut] = Field(default_factory=list)
    stored: int = 0
    duplicates: int = 0
    tasks: list[LLMTask] = Field(default_factory=list)     # AI tasks for the caller to do now (interactive)
    how_to: str | None = None
    triage_tasks_waiting: int = 0                           # bulk: sorting tasks queued (next_tasks hands them out)
    secrets_removed: int = 0                                # D-058: secrets removed before saving, all items
    not_stored: int = 0                                     # D-059: dropped by never-store rules, all items
    notes: list[str] = Field(default_factory=list)


def ingest(user_id: str, items: list[RawItem], interactive: bool = False, by: str = "user") -> IngestOut:
    c = ctx(user_id)
    if not items:
        raise KbError("validation", "no items")
    if len(items) > MAX_BATCH:
        raise KbError("validation", f"at most {MAX_BATCH} items per call", "send them in several batches")
    split = c.split
    out = IngestOut()
    now = timeutil.now_utc()
    new: list[Source] = []
    batch_hash: dict[str, str] = {}
    batch_ext: dict[str, str] = {}
    allow: dict = {}                                        # context → which known entries it may be matched to
    never = never_store.load(c.kp)                          # D-059: the owner's never-store rules
    dropped: dict[str, int] = {}                            # rule name → messages it dropped (for the reply)
    dropped_ids: dict[str, int] = {}                        # rule id → the same (for the counts)
    with trace.step("pipeline", f"ingest {len(items)} item(s)", interactive=interactive) as st:
        with trace.step("entity_match", "who is involved (senders, recipients, names in the text)") as ms:
            found_total, notes = 0, []
            for it in items:
                original = it
                text_, removed = scrub.clean(it.text)          # D-058: secrets never stored
                if removed:
                    it = it.model_copy(update={"text": text_})
                h = src_mod.source_hash(it.text, it.content_pointers)
                ext = src_mod.ext_key(it.channel, it.external_id)
                dup = (batch_ext.get(ext) if ext else None) or batch_hash.get(h) \
                    or src_mod.by_external_id(c.cp, it.channel, it.external_id) or src_mod.by_hash(c.cp, h)
                if dup and (dup in batch_hash.values() or src_mod.locate(c.cp, dup)):
                    tier = next((s.tier for s in new if s.id == dup), None) or \
                        src_mod.load(c.cp, dup, include_removed=True).tier          # a removed one: not again
                    out.items.append(IngestItemOut(source_id=dup, duplicate=True, tier=tier))
                    out.duplicates += 1
                    continue
                account = contexts.item_account(it.account, it.context)
                cx = contexts.load(c.kp)
                filed = None                                   # D-056: a rule or the owner chose its context
                if it.context and it.account:
                    if not cx.get(it.context.strip().lower()):
                        raise KbError("validation", f"no context called {it.context!r}",
                                      "the owner's contexts: " + cx.menu())
                    filed = cx.canonical(it.context.strip().lower())
                try:
                    here = contexts.context_for(c.kp, account)
                except contexts.NeedsContext as e:            # D-055: ask the owner, file nothing
                    if not (it.context and account and not account.startswith(contexts.NAMED)):
                        raise KbError("validation", str(e), f"ask the owner which context it belongs to — "
                                      f"{e.menu} — then send it again with `context`") from None
                    try:                                       # the owner said where: the account goes there
                        here = contexts.change(c.kp, it.context.strip().lower(), accounts=[account]).id
                    except ValueError as e2:
                        raise KbError("validation", str(e2), "list them with contexts") from None
                except ValueError as e:
                    raise KbError("validation", str(e), "list them with contexts") from None
                if filed == here:
                    filed = None                               # where its account files it anyway
                elif filed:
                    here = filed
                if never.rules:                                # D-059: after its context, before anything is saved
                    rule = never_store.first_match(contexts.load(c.kp), never, original,
                                                   here if account else contexts.load(c.kp).of_source(None))
                    if rule is not None:
                        dropped[rule.name] = dropped.get(rule.name, 0) + 1
                        dropped_ids[rule.id] = dropped_ids.get(rule.id, 0) + 1
                        out.items.append(IngestItemOut(source_id="", tier="not_stored", not_stored_by=rule.name))
                        out.not_stored += 1
                        continue
                here = contexts.load(c.kp).wall(here)          # people and things are matched within the wall
                if not account:
                    here = None                 # a note in the only context: matched against every one (D-046 item 2)
                if here not in allow:
                    allow[here] = contexts.matcher(c.kp, here, split)
                meta, n = mentions_mod.from_participants(c.kp, it.author, it.participants, split, allow[here])
                notes += n
                text = mentions_mod.from_text(c.kp, it.text, split, skip={m.entity_id for m in meta},
                                              allow=allow[here])
                s = Source(id=uuid7(), tier="inbox", channel=it.channel, priority=it.priority,
                           received_at=it.received_at or now, ingested_at=now, reference_time=it.reference_time,
                           context_ref=it.context_ref, author=it.author, participants=it.participants, text=it.text,
                           content_pointers=it.content_pointers, hash=h, external_id=it.external_id,
                           account=account, context=filed, mentions=meta + text, secrets_removed=removed)
                new.append(s)
                batch_hash[h] = s.id
                if ext:
                    batch_ext[ext] = s.id
                found_total += len(s.mentions)
                out.items.append(IngestItemOut(source_id=s.id, tier="inbox", mentions=len(s.mentions),
                                               secrets_removed=len(removed)))
                out.secrets_removed += len(removed)
            for n in notes:
                trace.note(n)
            ms["output"] = [{"source_id": s.id, "mentions": [m.model_dump() for m in s.mentions]} for s in new]
            ms["summary"] = f"{found_total} mentions across {len(new)} new item(s)"
        if new:
            commit_content(ContentCommitSet(user_id=user_id, reason="ingest", by=by, sources_put=new),
                           embedder=embedder())
            tasks = triage.create_tasks(user_id, new, interactive)
            if interactive:
                out.tasks, out.how_to = tasks, HOW_TO
            else:
                out.triage_tasks_waiting = len(tasks)
        out.stored = len(new)
        if dropped:                                            # D-059: counts only, nothing about the messages
            never_store.record(c.kp, dropped_ids)
            out.notes.append(never_store.summary(dropped))
            trace.note(never_store.summary(dropped))
        kinds = [k for s_ in new for k in s_.secrets_removed]
        if kinds:
            out.notes.append(scrub.summary(kinds))
            trace.note(scrub.summary(kinds))
        st["summary"] = f"{out.stored} stored, {out.duplicates} duplicate(s)" + \
            (f", {out.not_stored} not stored (never-store rules)" if out.not_stored else "")
    return out
