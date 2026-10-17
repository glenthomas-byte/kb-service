"""Recordings (plan 9.2, D-035 item 2): the AI's answers from one full run, kept so a replay needs no AI.

Each answer is stored under a key that survives a replay (ids do not — a replay makes new ones):

  triage:<message>                  one item of a (batched) triage answer — batches may form differently next time
  extract:<message>                 the extraction of one message
  dedupe:<message>:<new>|<known>    one verdict, by the names of the pair
  decompose:<question>  compose:<question>[:second]   the steps of answering a question
  classify_correction:<words> · learn:<message>       the rest, by their text
  answer:<question>                 every recorded answer to the question, in order (a client AI that answers
                                    from `retrieve` writes the answer itself, so there is no task): the replay
                                    uses the first for a first asking and the last for an asking after a correction

Ids inside answers are kept with what they stood for (`ids`: entry type and name, message title, fact
"From -relation-> To", event date and kind, schedule title and rule), so the replay can translate them to the new ids. `digest` is a hash of
the task's input with ids replaced the same way: when a replay builds a different input, the case is reported as
"input changed" (the recorded answer is still used).

Saved as JSON (one file per set): the personal recording in the repo, the business one beside the samples."""
import hashlib
import json
import re
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from kb import timeutil
from kb.quality import samples as samples_mod
from kb.quality.expect import ExpectationSet
from kb.tasks.models import LLMTask

UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


class Answer(BaseModel):
    key: str
    kind: str
    prompt_version: str
    digest: str
    result: dict[str, Any]
    model: str | None = None
    usage: dict[str, int] | None = None
    task_id: str
    done_at: str | None = None


class Recording(BaseModel):
    set: str
    made_from: str                         # the user the answers were taken from
    made_at: str
    answers: dict[str, Answer] = Field(default_factory=dict)
    ids: dict[str, dict[str, Any]] = Field(default_factory=dict)
    skipped: dict[str, int] = Field(default_factory=dict)     # kind → tasks that belong to nothing in the set

    def counts(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for a in self.answers.values():
            out[a.kind] = out.get(a.kind, 0) + 1
        return dict(sorted(out.items()))


# ---------------------------------------------------------------- what an id stood for
class Labeller:
    """Turns ids into stable labels (and back, in the replay) using one user's store."""

    def __init__(self, user_id: str, titles: dict[str, str]):
        from kb.content.layout import ContentPaths
        from kb.services.context import ctx
        self.c = ctx(user_id)
        self.cp = ContentPaths.for_user(user_id)
        self.titles = titles                 # message external id → title in the set
        self._links: dict[str, dict] | None = None
        self._events: dict[str, dict] | None = None
        self.cache: dict[str, dict[str, str]] = {}

    def _all_links(self) -> dict[str, dict]:
        if self._links is None:
            from kb.store import nodes
            self._links, names = {}, {}
            entities = [nodes._read(p) for p in nodes.iter_node_paths(self.c.kp)]
            names = {e.id: e.name for e in entities}
            for e in entities:
                for l in e.links:
                    self._links.setdefault(l.id, {"what": "fact", "from": names.get(l.from_id, "?"), "type": l.type,
                                                  "to": names.get(l.to_id, "?")})
        return self._links

    def _all_events(self) -> dict[str, dict]:
        if self._events is None:
            from kb.store import events as events_mod
            self._events = {ev.id: {"what": "event", "date": ev.occurred_on, "kind": ev.kind, "title": ev.title or ""}
                            for y in events_mod.years(self.c.kp) for ev in events_mod.read_year(self.c.kp, y)}
        return self._events

    def _all_series(self) -> dict[str, dict]:
        if not hasattr(self, "_series"):
            from kb.timeline import series as series_mod
            self._series = {x.id: {"what": "schedule", "title": x.title or "", "kind": x.kind, "rule": x.rule}
                            for x in series_mod.all_series(self.c.kp)}
        return self._series

    def label(self, i: str) -> dict[str, str]:
        if i in self.cache:
            return self.cache[i]
        from kb.content import sources as src_mod
        from kb.store import nodes
        out: dict[str, str] = {"what": "unknown"}
        try:
            e = nodes.load_node(self.c.kp, i, follow_merges=False)
            out = {"what": "entry", "type": e.type, "name": e.name, "names": [e.name, *e.aliases]}
        except (nodes.NodeNotFound, ValueError):
            try:
                s = src_mod.load(self.cp, i)
                out = {"what": "message", "title": self.titles.get(s.external_id or "", s.external_id or ""),
                       "text": " ".join((s.text or "").split())[:120]}
            except Exception:
                out = self._all_links().get(i) or self._all_events().get(i) or self._all_series().get(i) or out
        self.cache[i] = out
        return out

    def text(self, i: str) -> str:
        d = self.label(i)
        return {"entry": lambda: f"{d['type']}:{d['name']}", "message": lambda: f"message:{d['title']}",
                "fact": lambda: f"fact:{d['from']} -{d['type']}-> {d['to']}",
                "event": lambda: f"event:{d['date']} {d['kind']}",
                "schedule": lambda: f"schedule:{d['title']} {d['rule']}"}.get(d["what"], lambda: "id")()


def digest(obj: Any, lab: Labeller) -> str:
    """A hash of a task input with every id replaced by what it stood for."""
    s = json.dumps(obj, sort_keys=True, ensure_ascii=False)
    s = UUID.sub(lambda m: lab.text(m.group(0)), s)
    s = re.sub(r'"(today|date|weekday)": "[^"]*"', "", s)          # the run date is not part of the case
    return hashlib.sha256(s.encode()).hexdigest()[:16]


# ---------------------------------------------------------------- keys
def _title(lab: Labeller, source_id: str) -> str | None:
    d = lab.label(source_id)
    return d.get("title") if d["what"] == "message" else None


def split(t: LLMTask, lab: Labeller) -> list[tuple[str, dict]]:
    """(key, result) for each answer a task holds."""
    r = t.result or {}
    if t.kind == "triage":
        return [(f"triage:{_title(lab, it['source_id'])}", it) for it in r.get("items", [])
                if _title(lab, it.get("source_id", ""))]
    if t.kind == "extract":
        title = _title(lab, (t.parent_ref.get("source_ids") or [""])[0])
        return [(f"extract:{title}", r)] if title else []
    if t.kind == "dedupe":
        title = _title(lab, (t.parent_ref.get("source_ids") or [""])[0])
        pairs = {p["pair_id"]: p for p in t.input.get("pairs", [])}
        out = []
        for v in r.get("verdicts", []):
            p = pairs.get(v.get("pair_id"))
            if title and p:
                out.append((f"dedupe:{title}:{p['new'].get('name')}|{p['known'].get('name')}", v))
        return out
    if t.kind in ("decompose", "compose"):
        q = t.input.get("question", "")
        return [(f"{t.kind}:{q}" + (":second" if t.parent_ref.get("second_pass") else ""), r)]
    if t.kind == "classify_correction":
        return [(f"classify_correction:{t.input.get('text') or t.input.get('owner_said', '')}", r)]
    title = _title(lab, (t.parent_ref.get("source_ids") or [""])[0])
    return [(f"{t.kind}:{title}", r)] if title else []


def _ids_in(obj: Any) -> set[str]:
    return set(UUID.findall(json.dumps(obj)))


def record(user_id: str, s: ExpectationSet, done_tasks: list[LLMTask] | None = None) -> Recording:
    """The set's answers from a user's done tasks (latest answer wins for a key)."""
    from kb.tasks.queue import TaskPaths
    items = samples_mod.load(s.path.parent / s.messages_file)
    titles = {i["external_id"]: i["title"] for i in items}
    wanted_titles = {i["title"] for i in items}
    questions = {q.question for q in s.questions}
    owner_words = {c.owner_said for c in s.corrections}
    lab = Labeller(user_id, titles)
    if done_tasks is None:
        tp = TaskPaths.for_user(user_id)
        done_tasks = [LLMTask.model_validate_json(p.read_text()) for p in sorted(tp.done.rglob("*.json"))]
    rec = Recording(set=s.set, made_from=user_id, made_at=timeutil.iso(timeutil.now_utc()))
    for t in sorted(done_tasks, key=lambda t: (timeutil.iso(t.done_at) if t.done_at else "", t.id)):
        if t.status != "done" or t.result is None:
            continue
        kept = 0
        for key, result in split(t, lab):
            kind, _, rest = key.partition(":")
            belongs = (rest.split(":")[0] in wanted_titles if kind in ("triage", "extract", "dedupe", "learn")
                       else rest.removesuffix(":second") in questions if kind in ("decompose", "compose")
                       else rest in owner_words)
            if not belongs:
                continue
            rec.answers[key] = Answer(key=key, kind=t.kind, prompt_version=t.prompt_version,
                                      digest=digest(t.input, lab), result=result, model=t.model, usage=t.usage,
                                      task_id=t.id, done_at=timeutil.iso(t.done_at) if t.done_at else None)
            for i in _ids_in(result):
                rec.ids[i] = lab.label(i)
            kept += 1
        if not kept:
            rec.skipped[t.kind] = rec.skipped.get(t.kind, 0) + 1
    _answers(user_id, questions, lab, rec)
    rec.answers = dict(sorted(rec.answers.items()))
    rec.ids = dict(sorted(rec.ids.items()))
    return rec


def _answers(user_id: str, questions: set[str], lab: Labeller, rec: Recording) -> None:
    from kb.schema.models import Answer as AnswerRecord
    from kb.store import files
    d = lab.c.kp.record_dir("answers")
    found = sorted((files.read_json(p, AnswerRecord) for p in d.glob("*.json")) if d.exists() else [],
                   key=lambda a: a.created_at)
    by_q: dict[str, list] = {}
    for a in found:
        if a.question in questions:
            by_q.setdefault(a.question, []).append(a)
    for q, rows in by_q.items():
        result = {"answers": [{"answer": a.text, "cited": a.cited, "confidence": a.confidence,
                               "needs_clarification": a.needs_clarification, "wide": a.wide,
                               "asked_at": timeutil.iso(a.created_at)} for a in rows]}
        rec.answers[f"answer:{q}"] = Answer(key=f"answer:{q}", kind="answer", prompt_version="client",
                                            digest=digest(rows[-1].decomposition, lab), result=result,
                                            model=rows[-1].model, task_id=rows[-1].id,
                                            done_at=timeutil.iso(rows[-1].created_at))
        for i in _ids_in(result):
            rec.ids[i] = lab.label(i)


def save(rec: Recording, path: str | Path) -> Path:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(rec.model_dump_json(indent=1, exclude_none=True) + "\n")
    return p


def load(path: str | Path) -> Recording:
    return Recording.model_validate_json(Path(path).read_text())
