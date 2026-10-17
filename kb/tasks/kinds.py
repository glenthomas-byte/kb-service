"""Task kinds (plan 2.7): each kind has instructions (a prompt file), an output schema, its own checks and what
happens when it is done. Pipelines register their kinds: Phase 3 triage, Phase 4 extract / dedupe,
Phase 5 decompose / compose, D-021 learn. Phase 2 registers test.echo."""
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

PROMPTS = Path(__file__).resolve().parent.parent / "prompts"


@dataclass
class Kind:
    name: str
    output_schema: dict
    validate: Callable[[dict, "object"], list[str]] = lambda result, task: []
    on_done: Callable[[str, "object"], list] = lambda user_id, task: []     # → follow-up tasks
    prompt: str | None = None                                               # file stem; default = name

    def instructions(self) -> tuple[str, str]:
        """(prompt text, version) from kb/prompts/<prompt>.md (YAML-ish front matter)."""
        raw = (PROMPTS / f"{self.prompt or self.name}.md").read_text()
        meta, body = {}, raw
        if raw.startswith("---"):
            _, fm, body = raw.split("---", 2)
            for line in fm.strip().splitlines():
                k, _, v = line.partition(":")
                meta[k.strip()] = v.strip()
        return body.strip(), meta.get("version", "0")


_REGISTRY: dict[str, Kind] = {}
_PIPELINES = ("kb.ingest.triage", "kb.extract.extract", "kb.extract.resolve", "kb.extract.direct", "kb.retrieve.ask", "kb.correct.classify")          # modules that register kinds when imported
_loaded = False


def register(kind: Kind) -> None:
    _REGISTRY[kind.name] = kind


def _load() -> None:
    global _loaded
    if not _loaded:
        _loaded = True
        import importlib
        for m in _PIPELINES:
            importlib.import_module(m)


def get(name: str) -> Kind | None:
    _load()
    return _REGISTRY.get(name)


def names() -> list[str]:
    _load()
    return sorted(_REGISTRY)


# ---------------------------------------------------------------- test.echo (mechanism test)
def _echo_validate(result: dict, task) -> list[str]:
    want = task.input.get("text", "")[::-1]
    return [] if result.get("reversed") == want else [f"reversed should be {want!r}, got {result.get('reversed')!r}"]


register(Kind(name="test.echo",
              output_schema={"type": "object", "additionalProperties": False, "required": ["reversed"],
                             "properties": {"reversed": {"type": "string"}}},
              validate=_echo_validate))
