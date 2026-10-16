"""File connector: JSON lines of RawItems dropped in imports/<user>/ (plan 3.9 `kb ingest file`).

scope = a file name inside the user's own import folder (nothing outside it can be read — the scope may come from a
client); cursor = the number of lines already stored."""
import json
import os
from pathlib import Path

from pydantic import ValidationError

from kb import config
from kb.connectors import base
from kb.ingest.raw import RawItem
from kb.services.errors import KbError

PAGE = 500


def folder(user_id: str) -> Path:
    root = Path(os.environ.get("KB_IMPORTS_DIR") or config.get("storage", "imports_root", default="imports"))
    root = root if root.is_absolute() else config.ROOT / root
    return (root / user_id).resolve()


class FileConnector:
    name = "file"

    def pull(self, user_id: str, scope: str, cursor: str | None) -> tuple[list[RawItem], str | None]:
        d = folder(user_id)
        p = (d / scope).resolve()
        if p.parent != d or not p.is_file():
            raise KbError("validation", f"{scope!r} is not a file in your import folder",
                          f"put JSON-lines files in {d} and give the file name")
        start = int(cursor or 0)
        items, n = [], 0
        with open(p, encoding="utf-8") as f:
            for n, line in enumerate(f, 1):
                if n <= start or not line.strip():
                    continue
                try:
                    items.append(RawItem.model_validate(json.loads(line)))
                except (json.JSONDecodeError, ValidationError) as e:
                    raise KbError("validation", f"{scope} line {n}: {str(e).splitlines()[0]}") from None
                if len(items) >= PAGE:
                    return items, str(n)
        return items, str(max(n, start))


base.register(FileConnector())
