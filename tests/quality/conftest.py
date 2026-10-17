"""One replay of the personal set per test session, with the real local models (plan 9.6)."""
from pathlib import Path

import pytest

from kb.quality import expect, record, replay, report
from kb.services import context

ROOT = Path(__file__).resolve().parents[2]
SET = ROOT / "quality" / "personal" / "expected.yaml"


def real_models():
    """The recording's answers fit what the AI was shown, which similarity search chose: replays need the same local
    models as the run that was recorded (the fake test embedder offers other candidates)."""
    try:
        from kb.embed.base import get_embedder
        emb = get_embedder("local")
        emb.embed(["warm up"])
        return emb
    except Exception as e:                                 # no model files (offline, CI without the cache)
        pytest.skip(f"local embedding model unavailable: {type(e).__name__}")


def replay_personal(tmp, **patches):
    """A replay in its own users folder; `patches` = {"module.attr": value} applied for the run only."""
    mp = pytest.MonkeyPatch()
    mp.setenv("KB_USERS_ROOT", str(tmp / "users"))
    mp.delenv("KB_RERANKER", raising=False)
    for target, value in patches.items():
        mp.setattr(target, value)
    context.set_embedder(real_models())
    s = expect.load(SET)
    try:
        out = replay.run(s, record.load(SET.with_suffix(".recording.json")))
    finally:
        mp.undo()
    nums = report.numbers(out, set(s.messages), {q.id for q in s.questions}, {c.id for c in s.corrections})
    return s, out, nums


@pytest.fixture(scope="session")
def personal(tmp_path_factory):
    return replay_personal(tmp_path_factory.mktemp("replay"))
