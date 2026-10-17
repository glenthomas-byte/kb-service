"""The gate (plan 9.6, D-035 item 2): a replay must not do worse than the baseline.

The baseline (`<set>.baseline.json`, beside the set) lists the checks that passed when it was written and the numbers
that must not get worse. A check that passed and now fails — or has disappeared — fails the gate; new checks and
checks that start passing never do. Raising the baseline is a deliberate step: `kb quality baseline <set>`."""
import json
from pathlib import Path

from kb import timeutil
from kb.quality.replay import RunOut


def path_for(set_file: str | Path) -> Path:
    return Path(set_file).with_suffix(".baseline.json")


def write(set_file: str | Path, out: RunOut, nums: dict) -> Path:
    p = path_for(set_file)
    doc = {"set": out.set, "written_at": timeutil.iso(timeutil.now_utc()), "as_of": out.as_of,
           "passing": sorted(r.id for r in out.results if r.ok),
           "known_failing": sorted(r.id for r in out.results if not r.ok),
           "limits": {d: {"wrong_items": n["wrong_items"], "wrong_merges": n["wrong_merges"]}
                      for d, n in nums.items() if d != "all"}}
    p.write_text(json.dumps(doc, indent=1, ensure_ascii=False) + "\n")
    return p


def check(set_file: str | Path, out: RunOut, nums: dict) -> list[str]:
    """What got worse than the baseline (empty: the gate passes)."""
    p = path_for(set_file)
    if not p.exists():
        return [f"no baseline at {p}: write one with `kb quality baseline {set_file}`"]
    base = json.loads(p.read_text())
    now = {r.id: r for r in out.results}
    problems = []
    for i in base["passing"]:
        if i not in now:
            problems.append(f"check gone: {i} (if the expectation was changed on purpose, write a new baseline)")
        elif not now[i].ok:
            problems.append(f"now failing: {i} — {now[i].detail}")
    for d, lim in base.get("limits", {}).items():
        n = nums.get(d, {})
        for k, v in lim.items():
            if n.get(k, 0) > v:
                problems.append(f"{d}: {k} rose from {v} to {n.get(k)}")
    if out.gaps:
        problems += [f"gap: {g}" for g in out.gaps]
    return problems
