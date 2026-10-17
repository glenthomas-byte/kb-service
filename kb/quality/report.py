"""Numbers and reports for quality runs (plan 9.4): per domain, compared with the previous run of the same set and
mode. Reports go to `<set folder>/runs/<date>-<set>-<mode>.json` and `.md` (not kept in git)."""
import json
from collections import defaultdict
from pathlib import Path

from kb.quality.replay import RunOut

POSITIVE = {"entry", "fact", "detail", "says", "same", "event", "waits"}
NEGATIVE = {"no_entry", "no_fact", "no_detail", "nothing", "different", "asks_same"}


def _pct(a: int, b: int) -> float | None:
    return round(100 * a / b, 1) if b else None


def numbers(out: RunOut, message_scopes: set[str], question_ids: set[str], correction_ids: set[str]) -> dict:
    by_domain: dict[str, list] = defaultdict(list)
    for r in out.results:
        by_domain[r.domain or "?"].append(r)
    nums = {}
    for d, rs in sorted(by_domain.items()):
        msg = [r for r in rs if r.scope in message_scopes]
        pos = [r for r in msg if r.kind in POSITIVE]
        neg = [r for r in msg if r.kind in NEGATIVE]
        wrong_merges = [r for r in msg if r.kind == "different" and not r.ok]
        unasked = [r for r in msg if r.kind == "asks_same" and r.detail == "merged without asking"]
        q = defaultdict(list)
        for r in rs:
            if r.scope in question_ids:
                q[r.scope].append(r)
        cor = defaultdict(list)
        for r in rs:
            if r.scope in correction_ids:
                cor[r.scope].append(r)
        wrong = [r for r in neg if not r.ok and r.kind in ("no_fact", "no_entry", "no_detail", "nothing")]
        nums[d] = {
            "expected_found": f"{sum(r.ok for r in pos)}/{len(pos)}", "expected_found_pct": _pct(sum(r.ok for r in pos),
                                                                                                 len(pos)),
            "wrong_items": len(wrong), "wrong_merges": len(wrong_merges), "merged_without_asking": len(unasked),
            "precision_pct": _pct(max(out.stored_facts - len(wrong), 0), out.stored_facts) if out.stored_facts else None,
            "answers_right": f"{sum(all(x.ok for x in v) for v in q.values())}/{len(q)}",
            "answers_right_pct": _pct(sum(all(x.ok for x in v) for v in q.values()), len(q)),
            "corrections_hold": f"{sum(all(x.ok for x in v) for v in cor.values())}/{len(cor)}",
            "checks": f"{sum(r.ok for r in rs)}/{len(rs)}",
        }
    nums["all"] = {
        "messages": out.messages, "stored_facts": out.stored_facts,
        "held_for_owner": out.held, "held_per_message": round(out.held / out.messages, 2) if out.messages else None,
        "unconfirmed_claims": out.unconfirmed,
        "ai_tasks": sum(out.tasks.values()), "ai_tasks_per_message": round(sum(out.tasks.values()) / out.messages, 2)
        if out.messages else None,
        "tokens": out.usage or "not reported", "seconds": out.seconds,
        "gaps": len(out.gaps), "input_changed": len(out.input_changed),
    }
    return nums


def runs_dir(set_path: Path) -> Path:
    return set_path.parent / "runs"


def previous(set_path: Path, set_name: str, mode: str) -> dict | None:
    d = runs_dir(set_path)
    found = sorted(d.glob(f"*-{set_name}-{mode}.json")) if d.exists() else []
    return json.loads(found[-1].read_text()) if found else None


def compare(now: dict, before: dict | None) -> dict:
    if not before:
        return {}
    was = {r["id"]: r["ok"] for r in before["results"]}
    cur = {r["id"]: r["ok"] for r in now["results"]}
    return {"previous": before["started_at"],
            "newly_failing": sorted(i for i, ok in cur.items() if not ok and was.get(i) is True),
            "newly_passing": sorted(i for i, ok in cur.items() if ok and was.get(i) is False),
            "new_checks": sorted(i for i in cur if i not in was),
            "gone_checks": sorted(i for i in was if i not in cur)}


def markdown(doc: dict) -> str:
    lines = [f"# Quality run — {doc['set']} ({doc['mode']})", "",
             f"As of {doc['as_of']} · run {doc['started_at'][:19]}Z · {doc['numbers']['all']['seconds']} s", ""]
    for d, n in doc["numbers"].items():
        if d == "all":
            continue
        lines += [f"## {d}", "",
                  f"- expected items found: {n['expected_found']} ({n['expected_found_pct']}%)",
                  f"- wrong items stored: {n['wrong_items']} · wrong merges: {n['wrong_merges']}"
                  + (f" · merged without asking: {n['merged_without_asking']}" if n.get("merged_without_asking") else "")
                  + (f" · precision ≈ {n['precision_pct']}%" if n["precision_pct"] is not None else ""),
                  f"- answers right: {n['answers_right']}"
                  + (f" ({n['answers_right_pct']}%)" if n["answers_right_pct"] is not None else ""),
                  f"- corrections that hold: {n['corrections_hold']}", ""]
    a = doc["numbers"]["all"]
    lines += ["## Load and cost", "",
              f"- {a['messages']} messages → {a['stored_facts']} facts; {a['held_for_owner']} items held for the owner "
              f"({a['held_per_message']} per message); {a['unconfirmed_claims']} unconfirmed claims",
              f"- AI tasks: {a['ai_tasks']} ({a['ai_tasks_per_message']} per message) · tokens: {a['tokens']}",
              f"- gaps (no recorded answer / refused): {a['gaps']} · inputs that changed since recording: "
              f"{a['input_changed']}", ""]
    ch = doc.get("change") or {}
    if ch:
        lines += [f"## Since the previous run ({ch['previous'][:19]}Z)", ""]
        for k, label in (("newly_failing", "Now failing"), ("newly_passing", "Now passing")):
            lines += [f"**{label}:** " + (", ".join(ch[k]) if ch[k] else "none"), ""]
    fails = [r for r in doc["results"] if not r["ok"]]
    lines += ["## Failing checks", ""] + ([f"- `{r['id']}` — {r['detail']}" for r in fails] or ["none"]) + [""]
    if doc["gaps"]:
        lines += ["## Gaps", ""] + [f"- {g}" for g in doc["gaps"]] + [""]
    return "\n".join(lines)


def write(set_path: Path, set_name: str, out: RunOut, nums: dict) -> tuple[dict, Path]:
    doc = {**out.model_dump(), "numbers": nums}
    doc["change"] = compare(doc, previous(set_path, set_name, out.mode))
    d = runs_dir(set_path)
    d.mkdir(parents=True, exist_ok=True)
    stem = f"{out.started_at[:19].replace(':', '').replace('-', '')}-{set_name}-{out.mode}"
    (d / f"{stem}.json").write_text(json.dumps(doc, indent=1, ensure_ascii=False) + "\n")
    p = d / f"{stem}.md"
    p.write_text(markdown(doc))
    return doc, p
