"""Passages (D-016): sources are cut into ~passage_chars windows on line boundaries, deterministically, so
rebuild reproduces them without an LLM."""
from kb import config
from kb.schema.models import Chunk, Source


def cut(text: str, chars: int | None = None) -> list[str]:
    chars = chars or int(config.get("chunking", "passage_chars", default=700))
    out, buf = [], ""
    for line in text.splitlines():
        while len(line) > chars:  # a single very long line is split on the last space before the limit
            cut_at = line.rfind(" ", 0, chars)
            cut_at = cut_at if cut_at > chars // 2 else chars
            if buf.strip():
                out.append(buf.strip())
                buf = ""
            out.append(line[:cut_at].strip())
            line = line[cut_at:]
        if buf and len(buf) + len(line) + 1 > chars:
            out.append(buf.strip())
            buf = ""
        buf += line + "\n"
    if buf.strip():
        out.append(buf.strip())
    return [p for p in out if p]


def chunks_for(s: Source) -> list[Chunk]:
    return [Chunk(chunk_id=f"{s.id}:{i}", text=t) for i, t in enumerate(cut(s.text))]


def passages(s: Source) -> list[Chunk]:
    """A source's passages in any tier: the stored ones once archived, otherwise cut now (same ids either way)."""
    return s.chunks or chunks_for(s)
