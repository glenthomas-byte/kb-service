"""Sample messages for quality runs (plan 9.3): a notes file ("--- 01 | received 2026-08-04 | channel chat" blocks)
or a folder of Slack threads (one .txt per thread, header + "@author: text" lines). Each item has a `title` — the
key the expectations use (note_01, or the thread file name)."""
import re
from pathlib import Path


def from_notes(path: Path) -> list[dict]:
    out = []
    for block in re.split(r"\n(?=--- \d+ \|)", Path(path).read_text()):
        m = re.match(r"--- (\d+) \| received (\S+) \| channel (\S+)\n(.*)", block.strip(), re.S)
        if m:
            out.append({"title": f"note_{m.group(1)}", "channel": m.group(3), "text": m.group(4).strip(),
                        "received_at": f"{m.group(2)}T18:00:00+00:00", "external_id": f"note_{m.group(1)}"})
    return out


def from_threads(folder: Path) -> list[dict]:
    out = []
    for f in sorted(Path(folder).glob("*.txt")):
        raw = f.read_text()
        header = raw.partition("\n\n")[0]
        m = re.search(r"thread started (\d{4}-\d{2}-\d{2})(?: (\d{2}:\d{2}))?", header)
        if not m:
            continue
        src = re.search(r"source: slack (\S+) / (\S+)", header)
        out.append({"title": f.stem, "channel": "slack", "text": raw.strip(),
                    "received_at": f"{m.group(1)}T{m.group(2) or '12:00'}:00+00:00",
                    "external_id": f"{src.group(1)}/{src.group(2)}" if src else f.stem,
                    "context_ref": f"{src.group(1)}/{src.group(2)}" if src else None})
    return out


def load(path: str | Path) -> list[dict]:
    """The items in date order, from a notes file or a threads folder."""
    p = Path(path)
    items = from_threads(p) if p.is_dir() else from_notes(p)
    return sorted(items, key=lambda i: (i["received_at"], i["title"]))
