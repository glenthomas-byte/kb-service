"""Erasing (plan 13.2, D-038 item 2): an erasure request. Removing leaves the history and the backups holding the
entry or message, so it can be undone for 14 days; erasing takes it out of those too and cannot be undone.

  1. remove it as `delete_node` / `delete_source` do (if not removed already)
  2. cut what is left: an erased entry's tombstone keeps only its id and type, and the facts it was on keep no
     quotes; an erased message's facts keep no provenance from it, and its removed copy is cut to id + hash now
  3. rewrite the knowledge history with `git filter-repo`: the entry's names and the quotes and values it had (or the
     message's quotes) become "[erased]" in every version of every file, and the old versions are pruned
  4. operational files outside the history that hold it (AI tasks, retrieved material, traces) are deleted
  5. every backup of the user is deleted and a fresh one taken
  6. the erasure log (knowledge/erasures.jsonl) records what kind, which id, when, by whom — never the content

Messages that mention an erased entry are kept: they are the owner's messages; each is erased with --message.

Complete erase (`--complete`, D-040 item 1): every message that mentions the entry is erased whole as well, and what
might still point to it — short nicknames, its phone, email, birthday and other values — is looked for in what is left
and shown with the text around it (`preview`); the owner picks which go. Its log line says only that an erase
happened and when. Both modes say first how many backups go, and remind of copies the service cannot reach
(`backups.copy_command`, the AI clients' own history).
Command line only (`kb erase`), confirmed by typing the user id."""
import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from pydantic import BaseModel, Field

from kb import timeutil
from kb.schema.models import Entity, Proposal
from kb.services.context import ctx, embedder
from kb.services.errors import KbError, not_found
from kb.store import files, git, nodes
from kb.store.commit import CommitSet
from kb.store.layout import user_root

ERASED = "[erased]"
NAME_MIN = 3                                    # shorter names and nicknames are not replaced everywhere


class EraseOut(BaseModel):
    erased: str                                 # entry | message
    id: str
    replaced_strings: int
    history_commits: int
    files_deleted: list[str] = Field(default_factory=list)
    backups_deleted: int
    backup: str | None = None
    messages_erased: int = 0                    # complete erase: the messages about it
    leftovers_erased: int = 0
    outside: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


class Leftover(BaseModel):
    """Something that may still point to an erased entry, for the owner to keep or erase."""
    n: int
    where: str                                  # message | entry | timeline | answer
    ref: str                                    # the message, entry, event or answer id
    label: str                                  # what it is, for the owner
    excerpt: str                                # the text around the match
    value: str                                  # what goes when picked: the message id, else the field's whole text


class ErasePreview(BaseModel):
    target: str                                 # entry name (or "message")
    complete: bool
    backups: int
    oldest_backup: str | None = None
    messages: list[dict] = Field(default_factory=list)   # complete: the messages erased whole
    leftovers: list[Leftover] = Field(default_factory=list)
    outside: list[str] = Field(default_factory=list)     # copies the service cannot reach


def _outside(complete: bool) -> list[str]:
    from kb import config
    out = []
    if config.get("backups", "copy_command", default=None):
        out.append("backup copies sent elsewhere by backups.copy_command (delete them there)")
    if complete:
        out.append("your AI clients' own chat history (clear the conversations that mention it)")
        out.append("the original email, calendar, chat or call accounts the messages came from")
    return out


def _log_path(user_id: str) -> Path:
    return ctx(user_id).kp.root / "erasures.jsonl"


def erasure_log(user_id: str) -> list[dict]:
    p = _log_path(user_id)
    return list(files.read_jsonl(p)) if p.exists() else []


def _strings(x) -> list[str]:
    if isinstance(x, str):
        return [x]
    if isinstance(x, dict):
        return [s for v in x.values() for s in _strings(v)]
    if isinstance(x, list):
        return [s for v in x for s in _strings(v)]
    return []


def _entry_secrets(e: Entity) -> tuple[list[str], list[str]]:
    """(names, other strings): names are replaced as whole words, the rest wherever they appear."""
    names = [n for n in dict.fromkeys([e.name, *e.aliases]) if len(n) >= NAME_MIN]
    other = [*(p.evidence for p in e.provenance if p.evidence),
             *(p.evidence for l in e.links for p in l.provenance if p.evidence),
             *(s for s in _strings({**e.attributes, **{k: v for k, v in e.free_attributes.items()
                                                       if not k.startswith("_")}}) if len(s) >= 4),
             *(s for v in (e.claims or {}).values() for cl in v for s in _strings(cl.value) if len(s) >= 4),
             *(e.summary.splitlines() if e.summary else [])]
    return names, [s for s in dict.fromkeys(other) if s and len(s) >= 4 and s not in names]


def _message_secrets(c, source_ids: set[str]) -> list[str]:
    """The quotes the knowledge area took from these messages (one pass over it)."""
    out: list[str] = []
    for p in nodes.iter_node_paths(c.kp):
        e = nodes._read(p)
        out += [pv.evidence for l in e.links for pv in l.provenance if pv.source_id in source_ids and pv.evidence]
        out += [pv.evidence for pv in e.provenance if pv.source_id in source_ids and pv.evidence]
    for p in c.kp.record_files("proposals"):
        q = files.read_json(p, Proposal)
        if source_ids & set(q.source_ids):
            out += [l.evidence for l in q.links if l.evidence] + [ev.evidence for ev in q.proposed_events
                                                                  if getattr(ev, "evidence", None)]
    from kb.store import events as events_mod
    for y in events_mod.years(c.kp):
        out += [ev.provenance.evidence for ev in events_mod.read_year(c.kp, y)
                if ev.provenance.source_id in source_ids and ev.provenance.evidence]
    return [s for s in dict.fromkeys(out) if len(s) >= 4]


def _expressions(names: list[str], other: list[str]) -> str:
    """git filter-repo --replace-text rules; each string also as it is written inside JSON."""
    lines = []
    for n in names:
        for form in dict.fromkeys([n, json.dumps(n, ensure_ascii=False)[1:-1]]):
            lines.append(f"regex:(?i)(?<![\\w]){re.escape(form)}(?![\\w])==>{ERASED}")
    for s in other:
        for form in dict.fromkeys([s, json.dumps(s, ensure_ascii=False)[1:-1]]):
            lines.append(f"{form}==>{ERASED}" if "\n" not in form else f"regex:{re.escape(form)}==>{ERASED}")
    return "\n".join(lines) + "\n"


def _filter_repo() -> list[str]:
    exe = shutil.which("git-filter-repo") or str(Path(__import__("sys").executable).with_name("git-filter-repo"))
    if not Path(exe).exists():
        raise KbError("unavailable", "git-filter-repo is not installed", "pip install git-filter-repo")
    return [exe]


def _rewrite(repo: Path, names: list[str], other: list[str]) -> int:
    if not git.enabled():
        return 0
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as f:
        f.write(_expressions(names, other))
    try:
        r = subprocess.run([*_filter_repo(), "--force", "--quiet", "--replace-text", f.name], cwd=repo,
                           capture_output=True, text=True)
        if r.returncode != 0:
            raise KbError("internal", f"history rewrite failed: {r.stderr.strip() or r.stdout.strip()}",
                          "the files are unchanged; run kb erase again")
    finally:
        Path(f.name).unlink(missing_ok=True)
    for args in (("reflog", "expire", "--expire=now", "--all"), ("gc", "--prune=now", "--quiet")):
        git._run(repo, *args)
    git.tune(repo)
    return git.count(repo)


def _sweep_operational(user_id: str, needles: list[str]) -> list[str]:
    """Delete files outside the knowledge history and the content store that hold any needle (tasks, material,
    traces)."""
    root = user_root(user_id)
    gone = []
    keep = {root / "knowledge", root / "content"}          # content_dir elsewhere is never under root
    for p in sorted(root.rglob("*")):
        if not p.is_file() or any(k in p.parents for k in keep):
            continue
        try:
            text = p.read_text(errors="ignore")
        except OSError:
            continue
        if any(n in text or json.dumps(n, ensure_ascii=False)[1:-1] in text for n in needles):
            p.unlink()
            gone.append(str(p.relative_to(root)))
    return gone


def _cut_removed_messages(c, source_ids: set[str]) -> None:
    from kb.content import sources as src_mod
    with files.UserLock(c.cp.root):
        for p, s in list(src_mod.iter_removed(c.cp)):
            if s.id in source_ids:
                files.write_zstd_json(p, s.model_copy(update={
                    "text": "", "chunks": [], "content_pointers": [], "mentions": [], "participants": [],
                    "author": None, "classification": None, "context_ref": None}))


def _drop_messages(c, user_id: str, ids: list[str], by: str) -> tuple[list[str], list[str]]:
    """Remove the messages, take their quotes off facts that have other sources and cut their removed copies.
    (strings to replace in the history, needles for the operational files)"""
    from kb.content import sources as src_mod
    from kb.services import remove
    from kb.services.review import _commit
    if not ids:
        return [], []
    want = set(ids)
    other = _message_secrets(c, want)
    needles = list(ids)
    for mid in ids:
        s = src_mod.load(c.cp, mid, include_removed=True)
        if s.text:
            needles += [ln for ln in s.text.splitlines() if len(ln.strip()) >= 12]
        if s.removed_at is None:
            remove.remove_source(user_id, mid, "erasure request", by)
    stripped = []                                           # facts with other sources keep no trace of them
    for p in nodes.iter_node_paths(c.kp):
        ent = nodes._read(p)
        for l in ent.links:
            if l.from_id == ent.id and any(pv.source_id in want for pv in l.provenance):
                rest = [pv for pv in l.provenance if pv.source_id not in want]
                if rest:
                    stripped.append(l.model_copy(update={"provenance": rest}))
    if stripped:
        _commit(c, CommitSet(user_id=user_id, reason=f"erase {len(ids)} message(s)", by=by, links_upsert=stripped))
    _cut_removed_messages(c, want)
    return other, needles


# ---------------------------------------------------------------- complete erase: what else points to it
def _match(needle: str, text: str):
    """Short nicknames and numbers as whole words in the same case; the rest as whole words in any case."""
    flags = 0 if len(needle) < NAME_MIN or needle.replace("-", "").replace(" ", "").isdigit() else re.I
    return re.search(rf"(?<![\w]){re.escape(needle)}(?![\w])", text, flags)


def _phrase(s: str) -> str:
    return '"' + s.replace('"', " ") + '"'


def _excerpt(text: str, m) -> str:
    a, b = max(0, m.start() - 60), min(len(text), m.end() + 60)
    return ("…" if a else "") + " ".join(text[a:b].split()) + ("…" if b < len(text) else "")


def _leftover_needles(e: Entity, names: list[str]) -> list[str]:
    """Short nicknames (not replaced everywhere) and the entry's own values: phone, email, birthday, numbers."""
    out = [a for a in [e.name, *e.aliases] if 0 < len(a) < NAME_MIN]
    vals = {**e.attributes, **{k: v for k, v in e.free_attributes.items() if not k.startswith("_")}}
    for v in _strings(vals) + [str(v) for v in vals.values() if isinstance(v, (int, float)) and not isinstance(v, bool)]:
        v = v.strip()
        if len(v) >= 2 and v not in names:
            out.append(v)
            digits = re.sub(r"\D", "", v)
            if len(digits) >= 7 and digits != v:
                out.append(digits)                          # a phone number written without spaces
    return list(dict.fromkeys(out))


def _messages_about(c, e: Entity, names: list[str]) -> list[dict]:
    """Every message that mentions the entry: the mentions index, and the word index for its full names."""
    from kb.content import mentions as mentions_mod
    from kb.content import sources as src_mod
    from kb.content.store import text_index
    rows = {r["source_id"]: r for r in mentions_mod.sources(c.cp, e.id)}
    words = text_index(c.cp)
    for n in names:
        for h in words.search(_phrase(n), limit=1000):
            if h.source_id not in rows and _match(n, h.text):
                rows[h.source_id] = {"source_id": h.source_id}
    out = []
    for sid in rows:
        try:
            s = src_mod.load(c.cp, sid, include_removed=True)
        except KeyError:
            continue
        first = next((ln.strip() for ln in (s.text or "").splitlines() if ln.strip()), "")
        out.append({"id": sid, "received_at": timeutil.iso(s.received_at) if s.received_at else None,
                    "channel": s.channel, "first_line": first[:120]})
    return sorted(out, key=lambda r: r["received_at"] or "")


def _find_leftovers(c, e: Entity, needles: list[str], skip_messages: set[str]) -> list[Leftover]:
    from kb.content import sources as src_mod
    from kb.content.store import text_index
    from kb.store import events as events_mod
    found: dict[tuple[str, str], Leftover] = {}

    def add(where, ref, label, text, value=None):
        for nd in needles:
            if text and (m := _match(nd, text)):
                key = (ref, value or text)
                if key not in found:
                    found[key] = Leftover(n=0, where=where, ref=ref, label=label, excerpt=_excerpt(text, m),
                                          value=value or text)
                return
    for p in nodes.iter_node_paths(c.kp):                  # other entries: values, quotes, summaries, claims
        x = nodes._read(p)
        if x.id == e.id or x.tombstone:
            continue
        label = f'{x.type} "{x.name}"'
        for t in _strings({**x.attributes, **{k: v for k, v in x.free_attributes.items() if not k.startswith("_")}}):
            add("entry", x.id, label, t)
        for t in (x.summary or "").splitlines():
            add("entry", x.id, label, t)
        for l in x.links:
            if e.id not in (l.from_id, l.to_id):
                for pv in l.provenance:
                    add("entry", x.id, label, pv.evidence or "")
        for v in (x.claims or {}).values():
            for cl in v:
                for t in _strings(cl.value):
                    add("entry", x.id, label, t)
    for y in events_mod.years(c.kp):                       # the timeline
        for ev in events_mod.read_year(c.kp, y):
            label = f"timeline {ev.occurred_on}"
            add("timeline", ev.id, label, ev.title or "")
            add("timeline", ev.id, label, ev.provenance.evidence or "")
            for t in _strings(ev.attributes):
                add("timeline", ev.id, label, t)
    for p in c.kp.record_files("answers"):                 # saved answers
        d = files.read_json(p)
        for t in _strings({k: d.get(k) for k in ("question", "text")}):
            add("answer", d.get("id", p.stem), f"answer {str(d.get('created_at', ''))[:10]}", t)
    words = text_index(c.cp)                               # messages that are left
    for nd in needles:
        for h in words.search(_phrase(nd), limit=200):
            if h.source_id in skip_messages or not (m := _match(nd, h.text)):
                continue
            if (h.source_id, h.source_id) in found:
                continue
            try:
                s = src_mod.load(c.cp, h.source_id)
            except KeyError:
                continue
            when = timeutil.iso(s.received_at)[:10] if s.received_at else ""
            found[(h.source_id, h.source_id)] = Leftover(n=0, where="message", ref=h.source_id,
                                                         label=f"message {when} ({s.channel})",
                                                         excerpt=_excerpt(h.text, m), value=h.source_id)
    out = list(found.values())
    for i, x in enumerate(out, 1):
        x.n = i
    return out


def _load_entry(c, entry: str) -> Entity:
    try:
        e = nodes.load_node(c.kp, entry, follow_merges=False)
    except nodes.NodeNotFound:
        raise not_found(f"entry {entry}", "use find to look up ids") from None
    if e.free_attributes.get("_erased"):
        raise KbError("conflict", "this entry is already erased", None)
    return e


def preview(user_id: str, *, entry: str | None = None, message: str | None = None,
            complete: bool = False) -> ErasePreview:
    """What an erase will take before it is done: backups, and for a complete erase the messages erased whole and
    the possible leftovers to pick from."""
    from kb.jobs import backup as backup_mod
    if complete and not entry:
        raise KbError("validation", "a complete erase is for an entry", "--entry <id> --complete")
    c = ctx(user_id)
    bks = backup_mod.list_backups(user_id)
    out = ErasePreview(target="message", complete=complete, backups=len(bks),
                       oldest_backup=bks[0].name if bks else None, outside=_outside(complete))
    if entry:
        e = _load_entry(c, entry)
        out.target = e.name
        if complete:
            names, _ = _entry_secrets(e)
            out.messages = _messages_about(c, e, names)
            out.leftovers = _find_leftovers(c, e, _leftover_needles(e, names), {m["id"] for m in out.messages})
    return out


def erase(user_id: str, *, entry: str | None = None, message: str | None = None, by: str = "user",
          complete: bool = False, leftovers: list[Leftover] | None = None) -> EraseOut:
    """Erase an entry or a message. `complete` (an entry): also every message that mentions it, and the leftovers
    the owner picked from `preview` (a message is erased whole; a value or quote becomes "[erased]")."""
    from kb.jobs import backup as backup_mod
    from kb.services import remove
    from kb.services.review import _commit
    from kb.store.rebuild import rebuild
    if bool(entry) == bool(message):
        raise KbError("validation", "erase one entry or one message", "--entry <id> or --message <id>")
    if complete and not entry:
        raise KbError("validation", "a complete erase is for an entry", "--entry <id> --complete")
    c = ctx(user_id)
    now = timeutil.now_utc()
    notes: list[str] = []
    picked = leftovers or []
    if entry:
        e = _load_entry(c, entry)
        names0, _ = _entry_secrets(e)
        about = [m["id"] for m in _messages_about(c, e, names0)] if complete else []   # before the entry goes
        if not e.tombstone:
            remove.remove_entry(user_id, entry, "erasure request", by)
            e = nodes.load_node(c.kp, entry, follow_merges=False)
        names, other = _entry_secrets(e)
        cut = Entity(id=e.id, type=e.type, name=ERASED, tombstone=True, schema_version=e.schema_version,
                     created_at=e.created_at, updated_at=now,
                     free_attributes={"_erased": {"at": timeutil.iso(now), "by": by}})
        quiet = [l.model_copy(update={"provenance": [p.model_copy(update={"evidence": None}) for p in l.provenance]})
                 for l in e.links]                          # the copies on the other ends keep no quotes
        _commit(c, CommitSet(user_id=user_id, reason=f"erase {e.id}", by=by, entities_upsert=[cut],
                             links_upsert=quiet, refresh_summaries=True))
        needles, kind, target = [*names, *other, e.id], "entry", e.id
        if complete:
            drop = list(dict.fromkeys([*about, *(x.value for x in picked if x.where == "message")]))
            more, mneedles = _drop_messages(c, user_id, drop, by)
            values = [x.value for x in picked if x.where != "message"]
            other = list(dict.fromkeys([*other, *more, *values]))
            needles += [*mneedles, *values]
            kind = "entry (complete)"
        else:
            drop = []
            notes.append("messages that mention it are kept; erase one with kb erase --message <id>, or erase "
                         "them all with --complete")
    else:
        from kb.content import sources as src_mod
        try:
            src_mod.load(c.cp, message, include_removed=True)
        except KeyError:
            raise not_found(f"message {message}", "ask_memory's passages carry message ids") from None
        drop = [message]
        other, mneedles = _drop_messages(c, user_id, drop, by)
        names, needles, kind, target = [], mneedles, "message", message
    with files.UserLock(c.kp.root):
        commits = _rewrite(c.kp.root, names, other)
    deleted = _sweep_operational(user_id, needles)
    old = backup_mod.list_backups(user_id)
    for b in old:
        shutil.rmtree(b)
    rebuild(user_id, embedder=embedder())
    from datetime import timedelta
    from kb.jobs.compact import compact
    compact(user_id, keep=timedelta(0))                 # old index versions still hold it until cleaned
    line = {"at": timeutil.iso(now), "by": by, "kind": kind, "backups_deleted": len(old)}
    if not complete:
        line["id"] = target                             # a complete erase says only that one happened, and when
    files.append_jsonl(_log_path(user_id), line)
    git.commit(c.kp.root, f"{by}: erasure ({kind})", [_log_path(user_id)])
    fresh = backup_mod.backup(user_id)
    return EraseOut(erased=kind, id=target, replaced_strings=len(names) + len(other), history_commits=commits,
                    files_deleted=deleted, backups_deleted=len(old), backup=fresh.get("path"),
                    messages_erased=len(drop) if complete else 0,
                    leftovers_erased=len(picked), outside=_outside(complete), notes=notes)
