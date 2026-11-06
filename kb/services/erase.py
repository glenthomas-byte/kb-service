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
    notes: list[str] = Field(default_factory=list)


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


def _message_secrets(c, source_id: str) -> list[str]:
    out: list[str] = []
    for p in nodes.iter_node_paths(c.kp):
        e = nodes._read(p)
        out += [pv.evidence for l in e.links for pv in l.provenance if pv.source_id == source_id and pv.evidence]
        out += [pv.evidence for pv in e.provenance if pv.source_id == source_id and pv.evidence]
    for p in c.kp.record_files("proposals"):
        q = files.read_json(p, Proposal)
        if source_id in q.source_ids:
            out += [l.evidence for l in q.links if l.evidence] + [ev.evidence for ev in q.proposed_events
                                                                  if getattr(ev, "evidence", None)]
    from kb.store import events as events_mod
    for y in events_mod.years(c.kp):
        out += [ev.provenance.evidence for ev in events_mod.read_year(c.kp, y)
                if ev.provenance.source_id == source_id and ev.provenance.evidence]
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


def _cut_removed_message(c, source_id: str) -> None:
    from kb.content import sources as src_mod
    with files.UserLock(c.cp.root):
        for p, s in list(src_mod.iter_removed(c.cp)):
            if s.id == source_id:
                files.write_zstd_json(p, s.model_copy(update={
                    "text": "", "chunks": [], "content_pointers": [], "mentions": [], "participants": [],
                    "author": None, "classification": None, "context_ref": None}))


def erase(user_id: str, *, entry: str | None = None, message: str | None = None, by: str = "user") -> EraseOut:
    from kb.jobs import backup as backup_mod
    from kb.services import remove
    from kb.services.review import _commit
    from kb.store.rebuild import rebuild
    if bool(entry) == bool(message):
        raise KbError("validation", "erase one entry or one message", "--entry <id> or --message <id>")
    c = ctx(user_id)
    now = timeutil.now_utc()
    notes: list[str] = []
    if entry:
        try:
            e = nodes.load_node(c.kp, entry, follow_merges=False)
        except nodes.NodeNotFound:
            raise not_found(f"entry {entry}", "use find to look up ids") from None
        if e.free_attributes.get("_erased"):
            raise KbError("conflict", "this entry is already erased", None)
        if not e.tombstone:
            remove.remove_entry(user_id, entry, "erasure request", by)
            e = nodes.load_node(c.kp, entry, follow_merges=False)
        names, other = _entry_secrets(e)
        cut = Entity(id=e.id, type=e.type, name=ERASED, tombstone=True, schema_version=e.schema_version,
                     created_at=e.created_at, updated_at=now,
                     free_attributes={"_erased": {"at": timeutil.iso(now), "by": by}})
        ends = {}
        for l in e.links:                                   # the copies on the other ends keep no quotes
            other_id = l.to_id if l.from_id == e.id else l.from_id
            try:
                ends.setdefault(other_id, nodes.load_node(c.kp, other_id, follow_merges=False))
            except nodes.NodeNotFound:
                pass
        quiet = [l.model_copy(update={"provenance": [p.model_copy(update={"evidence": None}) for p in l.provenance]})
                 for l in e.links]
        _commit(c, CommitSet(user_id=user_id, reason=f"erase {e.id}", by=by, entities_upsert=[cut],
                             links_upsert=quiet, refresh_summaries=True))
        needles, kind, target = [*names, *other, e.id], "entry", e.id
        notes.append("messages that mention it are kept; erase one with kb erase --message <id>")
    else:
        from kb.content import sources as src_mod
        try:
            s = src_mod.load(c.cp, message, include_removed=True)
        except KeyError:
            raise not_found(f"message {message}", "use search_messages to look up ids") from None
        other = _message_secrets(c, message)
        if s.removed_at is None:
            remove.remove_source(user_id, message, "erasure request", by)
        stripped = []                                       # facts with other sources keep no trace of it
        for p in nodes.iter_node_paths(c.kp):
            ent = nodes._read(p)
            for l in ent.links:
                if l.from_id == ent.id and any(pv.source_id == message for pv in l.provenance):
                    rest = [pv for pv in l.provenance if pv.source_id != message]
                    if rest:
                        stripped.append(l.model_copy(update={"provenance": rest}))
        if stripped:
            _commit(c, CommitSet(user_id=user_id, reason=f"erase {message}", by=by, links_upsert=stripped))
        _cut_removed_message(c, message)
        names, needles, kind, target = [], [*other, message], "message", message
        if s.text:
            needles += [ln for ln in s.text.splitlines() if len(ln.strip()) >= 12]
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
    files.append_jsonl(_log_path(user_id), {"at": timeutil.iso(now), "by": by, "kind": kind, "id": target,
                                             "backups_deleted": len(old)})
    git.commit(c.kp.root, f"{by}: erasure ({kind})", [_log_path(user_id)])
    fresh = backup_mod.backup(user_id)
    return EraseOut(erased=kind, id=target, replaced_strings=len(names) + len(other), history_commits=commits,
                    files_deleted=deleted, backups_deleted=len(old), backup=fresh.get("path"), notes=notes)
