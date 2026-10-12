"""Load the 54 samples in received-date order and process them sequentially (resumable).

usage: .venv/bin/python run_samples.py [--limit N] [--domain personal|business] [--reset]
"""
import argparse
import re
import shutil
import sys
import time

import config
import pipeline
from report import stats
from store import Store


def load_business() -> list[dict]:
    out = []
    for f in sorted((config.SAMPLES_DIR / "business").glob("*.txt")):
        raw = f.read_text()
        header, _, body = raw.partition("\n\n")
        m = re.search(r"thread started (\d{4}-\d{2}-\d{2})(?: (\d{2}:\d{2}))?", header)
        when = f"{m.group(1)}T{m.group(2) or '12:00'}:00+00:00"
        out.append({"text": raw.strip(), "channel": "slack", "domain": "business", "received_at": when,
                    "title": f.stem, "origin": header.splitlines()[1] if "\n" in header else None})
    return out


def load_personal() -> list[dict]:
    raw = (config.SAMPLES_DIR / "personal" / "notes.txt").read_text()
    out = []
    for block in re.split(r"\n(?=--- \d+ \|)", raw):
        m = re.match(r"--- (\d+) \| received (\S+) \| channel (\S+)\n(.*)", block.strip(), re.S)
        if m:
            out.append({"text": m.group(4).strip(), "channel": m.group(3), "domain": "personal",
                        "received_at": f"{m.group(2)}T18:00:00+00:00", "title": f"note_{m.group(1)}"})
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--domain", choices=["personal", "business"])
    ap.add_argument("--reset", action="store_true", help="delete the prototype store first")
    args = ap.parse_args()
    if args.reset and config.DATA_DIR.exists():
        shutil.rmtree(config.DATA_DIR)
    store = Store()
    items = load_business() + load_personal()
    if args.domain:
        items = [i for i in items if i["domain"] == args.domain]
    items.sort(key=lambda i: i["received_at"])
    done = 0
    for it in items:
        s = pipeline.ingest(store, it["text"], it["channel"], it["domain"], it["received_at"], it["title"], it.get("origin"))
        if s["tier"] in ("archive", "archive_noise") and not s.get("error"):
            continue  # already processed (resume)
        s["error"] = None
        t0 = time.time()
        try:
            r = pipeline.process(store, s["id"])
        except Exception as e:
            print(f"!! {it['title']}: {type(e).__name__}: {str(e)[:300]}", flush=True)
            if type(e).__name__ == "NetworkDown":
                print("Network unavailable; stopping. Re-run (without --reset) to resume.")
                break
            if "all models failed" in str(e):
                print("Daily token budget exhausted on all models; re-run later to resume.")
                break
            continue
        p = r["proposal"]
        summary = "noise" if p is None else (
            f"{len(p['entities'])} ent ({sum(e['decision'] != 'match' for e in p['entities'])} new), "
            f"{len(p['links'])} links, {len(p['invalidations'])} inval, flags={','.join(p['flags']) or '-'}"
            f"{' AUTO' if p['would_auto_confirm'] else ''}")
        print(f"[{it['received_at'][:10]}] {it['title'][:48]:48} {time.time() - t0:5.1f}s  {summary}", flush=True)
        done += 1
        if args.limit and done >= args.limit:
            break
    import json
    print(json.dumps(stats(store), indent=2))


if __name__ == "__main__":
    sys.exit(main())
