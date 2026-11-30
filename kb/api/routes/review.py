"""Review, capture and other endpoints (plan 2.5). Thin: each calls one service function."""
from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Body, Depends, Query

from kb.api.deps import current_user, mcp
from kb.extract.apply import ProposalEdits
from kb.retrieve import answers as answers_mod
from kb.retrieve import ask as ask_mod
from kb.retrieve import retrieve as retrieve_mod
from kb.retrieve.conversation import ContextMemory
from kb.retrieve import query_plan as qp
from kb.retrieve.query_plan import QueryPlan
from kb.retrieve.retrieve import Material
from kb.schema.models import ContentPointer
from kb.ingest.raw import RawItem
from kb.services import ingest as ingest_svc
from kb.correct import changes as changes_mod
from kb.services import misc, questions, review
from kb.services.errors import KbError
from kb.services import store as store_svc
from kb.services import remove as remove_svc

router = APIRouter(prefix="/api", tags=["review"])
MEMORY_HELP = ("context_memory from the last answer's material in this conversation, unchanged (none: a new "
               "conversation): keeps the context the owner named, or the one the last answers came from")
RO, WRITE = mcp(read_only=True), mcp(read_only=False, idempotent=False)


# ---------------------------------------------------------------- review
@router.get("/proposals", operation_id="pending", response_model=review.PendingOut, openapi_extra=RO,
            summary="What is waiting for the owner's review")
def pending(kinds: list[str] | None = Query(None, description="extraction, correction, schema, …"),
            flags: list[str] | None = Query(None, description="e.g. merge_candidate, retraction, new_entity_type"),
            min_confidence: float | None = Query(None, ge=0, le=1), limit: int = Query(20, ge=1, le=100),
            cursor: str | None = Query(None),
            context: str | None = Query(None, max_length=40, description="only items from this context ('all': "
                                                                          "every one but the private ones)"),
            user: str = Depends(current_user)):
    """Items that need the owner's decision (possible duplicates, new types, 'never true', changes to the owner's own
    facts), oldest first, with a one-line summary, flags and totals by flag. Unconfirmed claims are listed by
    `unconfirmed` (or here with kinds=claim). Page with next_cursor."""
    return review.pending(user, kinds, flags, min_confidence, limit, cursor, context)


@router.get("/claims", operation_id="unconfirmed", response_model=review.PendingOut, openapi_extra=RO,
            summary="Unconfirmed claims: stored facts and details nobody has confirmed yet")
def unconfirmed(limit: int = Query(20, ge=1, le=100), cursor: str | None = Query(None),
                user: str = Depends(current_user)):
    """Each is already stored and used with a warning; confirm or reject it with its id, or let a later message
    that says the same thing confirm it."""
    return review.unconfirmed(user, limit, cursor)


@router.get("/claims/groups", operation_id="claim_groups", response_model=review.ClaimGroupsOut, openapi_extra=RO,
            summary="Unconfirmed claims grouped by the thread or message they came from")
def claim_groups(context: str | None = Query(None, max_length=40, description="only this context's ('all': every "
                                                                               "one but the private ones)"),
                 user: str = Depends(current_user)):
    """Newest thread first, each with the start of its first message and its claims. Confirm or reject a whole
    group with decide_claims (its claim ids)."""
    return review.claim_groups(user, context)


@router.post("/claims/decide", operation_id="decide_claims", response_model=review.DecideClaimsOut,
             openapi_extra=mcp(read_only=False, idempotent=True),
             summary="Confirm or reject several unconfirmed claims at once (a group from claim_groups)")
def decide_claims(ids: list[str] = Body(..., embed=True, min_length=1, max_length=200),
                  accept: bool = Body(..., embed=True, description="true: confirm all; false: reject all"),
                  reason: str | None = Body(None, embed=True, description="why they are rejected"),
                  user: str = Depends(current_user)):
    """Ids that are not open claims (already decided, or another kind) are skipped with the reason."""
    return review.decide_claims(user, ids, accept, reason)


@router.get("/proposals/{id}", operation_id="get_proposal", response_model=review.ProposalOut, openapi_extra=RO,
            summary="One proposal in full, with the messages it came from and where its evidence is in them")
def get_proposal(id: str, user: str = Depends(current_user)):
    return review.get_proposal(user, id)


@router.post("/proposals/{id}/confirm", operation_id="confirm", response_model=review.ConfirmOut,
             openapi_extra=mcp(read_only=False, idempotent=True),
             summary="Accept a proposal (optionally with edits) and save it to memory")
def confirm(id: str, edits: ProposalEdits | None = Body(None, embed=True, description="changes before accepting: "
            "entities {ref: {name, type, attributes}}, links {index: {attributes, valid_from, valid_to, drop}}, "
            "invalidations {index: {drop}}"), user: str = Depends(current_user)):
    """Confirming again returns the original result. A possible duplicate must be settled first with merge or
    reject_merge."""
    return review.confirm(user, id, edits)


@router.post("/proposals/{id}/reject", operation_id="reject", response_model=review.RejectOut, openapi_extra=WRITE,
             summary="Decline a proposal; nothing is saved to memory")
def reject(id: str, reason: str | None = Body(None, embed=True, max_length=500),
           save_test_case: bool = Body(True, embed=True, description="keep it as a test case for quality checks"),
           user: str = Depends(current_user)):
    return review.reject(user, id, reason, save_test_case)


@router.post("/proposals/{id}/undo", operation_id="undo_proposal", response_model=review.UndoOut,
             openapi_extra=mcp(read_only=False, destructive=True, idempotent=True),
             summary="Undo everything one automatically stored extraction added (nothing is deleted)")
def undo_proposal(id: str, user: str = Depends(current_user)):
    """Its facts are withdrawn, entries only it created are hidden, details it added are removed, facts it ended are
    current again, and its waiting items are withdrawn. The message stays; history keeps what happened."""
    return review.undo_proposal(user, id)


@router.post("/merge", operation_id="merge", response_model=review.MergeOut,
             openapi_extra=mcp(read_only=False, destructive=True, idempotent=False),
             summary="Merge two entries that are the same thing (e.g. a nickname and a full name)")
def merge(keep_id: str = Body(..., embed=True), drop_id: str = Body(..., embed=True),
          reason: str | None = Body(None, embed=True, max_length=500), user: str = Depends(current_user)):
    """drop_id's facts, nicknames and details move to keep_id; drop_id then points to keep_id."""
    return review.merge(user, keep_id, drop_id, reason)


@router.post("/reject_merge", operation_id="reject_merge", response_model=review.RejectMergeOut, openapi_extra=WRITE,
             summary="Record that two entries are different things (stops them being suggested as duplicates)")
def reject_merge(a_id: str = Body(..., embed=True), b_id: str = Body(..., embed=True),
                 reason: str = Body(..., embed=True, max_length=500), user: str = Depends(current_user)):
    return review.reject_merge(user, a_id, b_id, reason)


@router.post("/split", operation_id="split", response_model=review.SplitOut,
             openapi_extra=mcp(read_only=False, destructive=True, idempotent=False),
             summary="Split one entry into two (when two different things were stored as one)")
def split(node_id: str = Body(..., embed=True), new_name: str = Body(..., embed=True, min_length=1),
          move_link_ids: list[str] = Body(..., embed=True, description="facts that belong to the new entry"),
          move_aliases: list[str] = Body([], embed=True), reason: str | None = Body(None, embed=True),
          user: str = Depends(current_user)):
    return review.split(user, node_id, new_name, move_link_ids, move_aliases, reason)


@router.post("/schema/propose", operation_id="schema_propose", response_model=review.SchemaProposeOut,
             openapi_extra=WRITE, summary="Propose a vocabulary change: a new type, detail, relation or event kind, "
                                          "widening a relation, or a rename (always waits for the owner)")
def schema_propose(change: dict[str, Any] = Body(..., embed=True, description=(
        "exactly one of: add_entity_type {name, description (what this kind of thing is), attributes{attr: type}}, add_attribute {type, name, attr_type}, "
        "add_link_type {name, from[], to[], attributes{}}, add_event_kind {name, description}, "
        "add_link_endpoint {link_type, side: from|to, entity_type} (e.g. related_to may link a person to a pet), "
        "rename {kind: entity_type|link_type|attribute, from, to, type (attribute only)} (the owner's own terms; "
        "stored data follows, the old name stays understood)")),
        reason: str | None = Body(None, embed=True), user: str = Depends(current_user)):
    return review.schema_propose(user, change, reason)


@router.post("/correct", operation_id="correct", openapi_extra=WRITE,
             description=changes_mod.tool_help() + " add_fact type: one of " + ", ".join(qp.LINK_TYPES) + ".",
             summary="Correct memory with the owner's words, turned into changes (format below), applied at once")
def correct(text: str = Body(..., embed=True, max_length=2000, description="what the owner said, word for word"),
            answer_id: str | None = Body(None, embed=True, description="the answer being corrected"),
            node_id: str | None = Body(None, embed=True, description="the entry being corrected"),
            changes: dict[str, Any] | None = Body(None, embed=True, description=(
                "{operations: [...]} — see the description; ids from ask_memory's material, get_answer or get_node")),
            user: str = Depends(current_user)) -> dict[str, Any]:
    """The owner's correction is applied at once (undo_proposal reverses it). If it is unclear whether something
    was never true or is just no longer true, send ask_owner alone and put its question to the owner first."""
    if changes is None and not (node_id and review._ATTR_EDIT.match(text)):
        raise KbError("validation", "correct needs the owner's words turned into `changes`",
                      "call correct again with the same `text` and changes = {operations: [...]} — see this tool's "
                      "description for the operations")
    r = review.correct(user, text, answer_id, node_id, changes=changes)
    return r.model_dump(mode="json")


# ---------------------------------------------------------------- capture, feed, export
@router.post("/capture", operation_id="capture", response_model=misc.CaptureOut, openapi_extra=WRITE,
             summary="Store a note or message in memory")
def capture(text: str = Body(..., embed=True, min_length=1, max_length=20000),
            channel: str = Body("chat", embed=True, description="chat, email, slack, zoom, …"),
            priority: Literal["high", "normal"] = Body("high", embed=True),
            reference_time: str | None = Body(None, embed=True, description="when the content is about (ISO, partial ok)"),
            context_ref: str | None = Body(None, embed=True), author: str | None = Body(None, embed=True),
            content_pointers: list[ContentPointer] = Body([], embed=True),
            context: str | None = Body(None, embed=True, max_length=40, description="the owner's context it belongs "
                                                                                    "to (asked when unclear)"),
            user: str = Depends(current_user)):
    """Stored immediately in the content area; the same text twice is recognised. From Phase 3 the reply includes AI
    tasks (triage) for you to do."""
    return misc.capture(user, text, channel, priority, reference_time, context_ref, author, content_pointers, context)


@router.post("/store", operation_id="store", response_model=store_svc.StoreOut, openapi_extra=WRITE,
             description=store_svc.HOW,
             summary="Store data in memory: messages from any source (email, Slack, notes…), calendar events, call "
                     "transcripts or contacts")
def store(kind: Literal["message", "calendar_event", "transcript", "contact"] = Body(..., embed=True),
          items: list[dict[str, Any]] = Body(..., embed=True, min_length=1, max_length=store_svc.MAX_ITEMS,
                                             description="1 or more items of that kind (fields: see the description)"),
          account: str | None = Body(None, embed=True, max_length=300,
                                     description="the account it came through (email address, calendar, Slack "
                                                 "workspace, address book): decides the context"),
          context: str | None = Body(None, embed=True, max_length=40,
                                     description="where the owner said it belongs (a context id; from the "
                                                 "connector, or asked when the memory sends the call back)"),
          connector: str | None = Body(None, embed=True, max_length=40,
                                       description="the connector it came through (its id from sources): its "
                                                   "context and routing rules apply"),
          sync_run: str | None = Body(None, embed=True, description="during a memsync: its run_id (refused once "
                                                                    "the owner stops it)"),
          user: str = Depends(current_user)):
    from kb.services import sources as sources_svc
    sources_svc.check_run(user, sync_run)
    return store_svc.store(user, kind, items, account, context, connector)


@router.post("/ingest/batch", operation_id="ingest_batch", response_model=ingest_svc.IngestOut,
             openapi_extra=WRITE, summary="Store many messages at once, from any origin (Slack, email, a script…)")
def ingest_batch(items: list[RawItem] = Body(..., embed=True, min_length=1, max_length=ingest_svc.MAX_BATCH,
                 description="each: channel, text, and optionally received_at, external_id (for dedupe), "
                             "context_ref (thread), author and participants {name, email, handle}"),
                 user: str = Depends(current_user)):
    """Each item is stored in the content area and indexed; resending the same item (same external_id or the same
    text) is recognised. People named as author or participants are matched to known entries."""
    return ingest_svc.ingest(user, items, interactive=False)


@router.get("/feed", operation_id="feed_read", response_model=misc.FeedOut, openapi_extra=RO,
            summary="The change log: everything that changed since a sequence number")
def feed_read(since_seq: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=1000),
              area: Literal["knowledge", "content"] = Query("knowledge"), user: str = Depends(current_user)):
    return misc.feed_read(user, since_seq, limit, area)


@router.get("/correction_schema", operation_id="correction_schema", openapi_extra=RO,
            summary="How to turn the owner's correction into operations for correct: format, operations, examples")
def correction_schema(user: str = Depends(current_user)) -> dict[str, Any]:
    from kb.correct import changes
    return changes.schema_for(user)


@router.get("/query_schema", operation_id="query_schema", openapi_extra=RO,
            summary="How to break a question down for ask_structured / retrieve: format, vocabulary, examples")
def query_schema(user: str = Depends(current_user)) -> dict[str, Any]:
    return misc.query_schema(user)


@router.post("/export", operation_id="export", response_model=misc.ExportOut,
             openapi_extra=mcp(read_only=True, idempotent=False), summary="Export the knowledge area as a git bundle")
def export(user: str = Depends(current_user)):
    return misc.export(user)


# ---------------------------------------------------------------- registered now, built later (final signatures)
@router.post("/ask", operation_id="ask", response_model=ask_mod.AskOut,
             openapi_extra=mcp(read_only=False, idempotent=False),
             summary="Ask a question in plain words; returns AI tasks (break it down, then write the answer)")
def ask(question: str = Body(..., embed=True, max_length=2000), as_of: str | None = Body(None, embed=True),
        search_messages: bool = Body(True, embed=True), context_memory: ContextMemory | None = Body(None, embed=True, description=MEMORY_HELP),
        user: str = Depends(current_user)):
    """For callers without their own reasoning. A client AI should prefer query_schema → retrieve → record_answer
    (fewer round trips). Do the returned decompose task, then the compose task that follows it; the compose reply
    carries answer_id."""
    return ask_mod.ask(user, question, as_of, search_messages, context_memory)


@router.post("/ask_structured", operation_id="ask_structured", response_model=ask_mod.AskOut,
             openapi_extra=mcp(read_only=False, idempotent=False),
             summary="Ask with a breakdown you supply; returns the compose task (material included)")
def ask_structured(plan: QueryPlan = Body(..., embed=True), search_messages: bool = Body(True, embed=True),
                   context_memory: ContextMemory | None = Body(None, embed=True, description=MEMORY_HELP), user: str = Depends(current_user)):
    return ask_mod.ask_structured(user, plan, search_messages, context_memory)


@router.post("/ask_memory", operation_id="ask_memory", response_model=Material,
             openapi_extra=mcp(read_only=True, idempotent=False), description=questions.HOW,
             summary="Ask the memory a question: returns what it knows (things, facts, events, message passages, each "
                     "with an id to cite); then answer and call record_answer")
def ask_memory(question: str = Body(..., embed=True, max_length=2000,
                                    description="the user's question, in their own words"),
               plan: qp.Breakdown | None = Body(None, embed=True, description="the question broken down (format in "
                                                "the description)"),
               wide: bool = Body(False, embed=True, description="second try when nothing fitted: drop the relation / "
                                                               "period / status filters and search all messages"),
               context_memory: ContextMemory | None = Body(None, embed=True, description=MEMORY_HELP),
               user: str = Depends(current_user)):
    return questions.ask_memory(user, question, plan, wide, context_memory)


@router.post("/retrieve", operation_id="retrieve", response_model=Material, openapi_extra=mcp(read_only=True, idempotent=False),
             summary="The material to answer a question from: the things meant, the facts that fit, encounters and "
                     "message passages, each with an id to cite — no server AI")
def retrieve(plan: QueryPlan = Body(..., embed=True, description="the question broken down (format: query_schema)"),
             search_messages: bool = Body(True, embed=True, description="also search the original messages"),
             wide: bool = Body(False, embed=True, description="second try: drop the relation / period / status "
                                                             "filters and search all messages"),
             context_memory: ContextMemory | None = Body(None, embed=True, description=MEMORY_HELP),
             user: str = Depends(current_user)):
    """The default way to ask (D-031): break the question down with query_schema, call this, write the answer from
    the returned items citing their ids, then call record_answer. Excluded facts are counted with their reasons."""
    return retrieve_mod.retrieve(user, plan, search_messages, wide, context_memory)


@router.post("/answers", operation_id="record_answer", response_model=answers_mod.RecordOut,
             openapi_extra=mcp(read_only=False, idempotent=False),
             summary="Record the answer you wrote from ask_memory's material: checked, saved, and learned from")
def record_answer(material_id: str = Body(..., embed=True), answer: str = Body(..., embed=True, max_length=8000),
                  cited: list[str] = Body(..., embed=True, description="the fact / encounter / passage ids you used"),
                  confidence: float = Body(..., embed=True, ge=0, le=1),
                  needs_clarification: str | None = Body(None, embed=True, max_length=500,
                                                         description="a question back to the user instead of an answer"),
                  model: str | None = Body(None, embed=True), user: str = Depends(current_user)):
    """Refused if it cites an id that was not in the material, or cites nothing although there was material. The
    reply lists caveats to tell the user (unconfirmed claims, unprocessed messages, possible duplicates) and learn
    tasks to do now: they store the facts the answer found only in messages."""
    return answers_mod.record_answer(user, material_id, answer, cited, confidence, needs_clarification, model)


@router.get("/answers/{id}", operation_id="get_answer", response_model=answers_mod.AnswerOut, openapi_extra=RO,
            summary="A recorded answer: the question, its breakdown, the answer, what it cited, its caveats")
def get_answer(id: str, user: str = Depends(current_user)):
    return answers_mod.get_answer(user, id)


@router.post("/search", operation_id="search", response_model=ask_mod.AskOut,
             openapi_extra=mcp(read_only=False, idempotent=False), summary="Same as ask (the plan's original name)")
def search(question: str = Body(..., embed=True, max_length=2000), as_of: str | None = Body(None, embed=True),
           user: str = Depends(current_user)):
    return ask_mod.ask(user, question, as_of)


@router.delete("/nodes/{id}", operation_id="delete_node", response_model=remove_svc.RemoveOut,
               openapi_extra=mcp(read_only=False, destructive=True),
               summary="Remove an entry from memory (its facts are withdrawn); undoable for 14 days")
def delete_node(id: str, reason: str | None = Query(None, max_length=500, description="why, in the owner's words"),
                user: str = Depends(current_user)):
    """Only when the owner asks for it. The entry leaves every search and answer at once; undo_proposal with the
    returned proposal_id brings it back (with its facts as they were) until undo_until. Two entries that are the
    same thing are merged, not removed."""
    return remove_svc.remove_entry(user, id, reason)
