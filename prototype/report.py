"""Measurements for D-015 (approval policy) and per-domain quality (D-014)."""
import json
from collections import Counter, defaultdict

import config
from store import Store


def stats(store: Store) -> dict:
    by_dom = defaultdict(lambda: Counter())
    flags = defaultdict(Counter)
    for s in store.d["sources"].values():
        d = s["domain_truth"]
        c = by_dom[d]
        c["sources"] += 1
        if s.get("error"):
            c["errors"] += 1
        if s["tier"] == "archive_noise":
            c["triaged_as_noise"] += 1
        p = store.d["proposals"].get(s.get("proposal_id") or "")
        if not p:
            continue
        c["proposals"] += 1
        if not p["has_content"]:
            c["empty_proposals"] += 1
            continue
        c["new_entities"] += sum(1 for e in p["entities"] if e["decision"] != "match")
        c["matched_entities"] += sum(1 for e in p["entities"] if e["decision"] == "match")
        c["links"] += len(p["links"])
        c["invalidations"] += len(p["invalidations"])
        c["dropped_items"] += len(p["dropped"])
        c["would_auto_confirm (plan policy)"] += int(p["would_auto_confirm"])
        c["needs_review (plan policy)"] += int(not p["would_auto_confirm"])
        c["needs_review (option B)"] += int(p["needs_review_b"])
        if p["decision"]:
            c[f"decision_{p['decision']}"] += 1
        for f in p["flags"]:
            flags[d][f] += 1
    usage = Counter()
    up = config.DATA_DIR / "usage.jsonl"
    if up.exists():
        for line in up.read_text().splitlines():
            r = json.loads(line)
            usage[f"{r['task']}:{r['model']}"] += (r["prompt_tokens"] or 0) + (r["completion_tokens"] or 0)
    live = store.entities()
    return {
        "mode": config.MODE,
        "by_domain": {d: dict(c) for d, c in by_dom.items()},
        "flags_by_domain": {d: dict(c) for d, c in flags.items()},
        "graph": {"entities": len(live), "by_type": dict(Counter(e["type"] for e in live)),
                  "links_active": sum(1 for l in store.d["links"].values() if l["status"] == "active" and not l.get("valid_to")),
                  "links_ended": sum(1 for l in store.d["links"].values() if l["status"] == "active" and l.get("valid_to")),
                  "links_retracted": sum(1 for l in store.d["links"].values() if l["status"] == "retracted"),
                  "events": len(store.d["events"]),
                  "suspected_duplicates": sum(1 for x in store.d["identity_links"] if x["status"] == "suspected")},
        "tokens_by_task_model": dict(usage),
        "answers": len(store.d["answers"]),
    }


if __name__ == "__main__":
    print(json.dumps(stats(Store()), indent=2))
