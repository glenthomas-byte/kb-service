"""The server executor (Phase 12, plan A.12, D-042): the service does AI tasks itself with a configured provider,
for the kinds whose `llm_tasks.executors` list includes "server" — the caller's AI stays the default (D-022).

  order of preference   [server, …]  the server takes the task at once
                        [client, server]  the server takes it after it has waited `server_after_minutes` (30)
                        [client]  never
  models                llm_tasks.server_models[<provider>][small | large], each kind's size from llm.*_model
  budget                llm_tasks.daily_budget_usd per user per day (a user's own config.yaml may change it);
                        spend from the tokens each call reports and llm_tasks.prices; past it, the tasks wait
                        for the client until the next day
  a rejected result     sent back once with the reasons (a repair); still rejected → the task goes back to
                        waiting with the reason, and the server does not take it again
  rate limited          the task goes back; this user's round stops

  calls                 llm_tasks.daily_calls per user per day for every provider (D-048): Claude Code (the
                        owner's plan) and a local model cost no dollars, so the number of calls is their limit

Runs every minute in `kb serve` when a provider is set (server_provider), or with `kb tasks work <user>` —
`--now` does every waiting task (of `--kinds`) whatever the executors setting, `--until-empty` keeps going while
tasks follow (sorted → facts found → duplicates checked), `--provider` picks another provider for this run.
MCP sampling (the client's own model asked through the connection) is not built: D-042 item 6."""
from datetime import datetime, timedelta

from pydantic import BaseModel, Field

from kb import config, timeutil
from kb.logging import get_logger
from kb.services.errors import KbError
from kb.store import files
from kb.store.layout import user_root
from kb.tasks import providers, queue

log = get_logger(__name__)
SERVER_NOTE = "server:"
SIZE_OF = {"triage": "triage_model", "extract": "extract_model", "learn": "extract_model",
           "dedupe": "extract_model", "decompose": "compose_model", "compose": "compose_model",
           "classify_correction": "classify_model"}
DEFAULT_MODELS = {"anthropic": {"small": "claude-haiku-5-5", "large": "claude-opus-5-5"},
                  "groq": {"small": "openai/gpt-oss-20b", "large": "openai/gpt-oss-120b"},
                  "claude-code": {"small": "haiku", "large": "opus"},
                  "fake": {"small": "fake-small", "large": "fake-large"}}
DEFAULT_PRICES = {"claude-opus-5-5": [4.0, 20.0], "claude-sonnet-5-5": [2.0, 10.0], "claude-haiku-5-5": [0.10, 0.50],
                  "openai/gpt-oss-120b": [0.15, 0.60], "openai/gpt-oss-20b": [0.075, 0.30]}


class WorkOut(BaseModel):
    user: str
    done: int = 0
    repaired: int = 0
    given_back: list[str] = Field(default_factory=list)      # "<task id>: why"
    spent_usd: float = 0.0
    budget_left_usd: float | None = None
    calls: int = 0
    stopped: str | None = None                               # budget | call cap | rate limited | no provider
    provider: str | None = None


def provider_name() -> str | None:
    return config.get("llm_tasks", "server_provider", default=None) or None


def wait_before(kind: str) -> timedelta | None:
    """How long a task of this kind waits for the client before the server takes it; None = never."""
    prefs = (config.get("llm_tasks", "executors", default={}) or {}).get(kind, ["client"])
    if "server" not in prefs:
        return None
    if prefs[0] == "server":
        return timedelta(0)
    return timedelta(minutes=float(config.get("llm_tasks", "server_after_minutes", default=30)))


def model_for(kind: str, provider: str) -> tuple[str, str]:
    """(model, effort) for a kind: its size from llm.<kind>_model; small → low effort."""
    size = config.get("llm", SIZE_OF.get(kind, "extract_model"), default="large")
    models = {**DEFAULT_MODELS.get(provider, {}),
              **((config.get("llm_tasks", "server_models", default={}) or {}).get(provider) or {})}
    model = models.get(size) or models.get("large")
    if not model:
        raise providers.ProviderError(f"no model set for {provider}: llm_tasks.server_models.{provider}.{size}")
    return model, "low" if size == "small" else "medium"


FREE = {"claude-code", "local"}           # no dollars: the owner's Claude plan, or a model on the VM


def calls_today(user_id: str, now: datetime | None = None) -> int:
    p = _ledger(user_id, timeutil.local_date(now or timeutil.now_utc()).isoformat())
    return int(files.read_json(p).get("calls", 0)) if p.exists() else 0


def call_cap(user_id: str) -> int:
    return int(config.get("llm_tasks", "daily_calls", default=500, user_dir=user_root(user_id)))


def cost(model: str, usage: dict) -> float:
    prices = {**DEFAULT_PRICES, **(config.get("llm_tasks", "prices", default={}) or {})}
    # a model not in the table is priced as the dearest one, so the budget still holds
    p_in, p_out = prices.get(model) or max(prices.values(), key=lambda p: p[0] + p[1])
    return (usage.get("input", 0) * p_in + usage.get("output", 0) * p_out) / 1_000_000


# ---------------------------------------------------------------- the daily ledger
def _ledger(user_id: str, day: str):
    return user_root(user_id) / "tasks" / "server_spend" / f"{day}.json"


def spent(user_id: str, now: datetime | None = None) -> float:
    p = _ledger(user_id, timeutil.local_date(now or timeutil.now_utc()).isoformat())
    return float(files.read_json(p).get("usd", 0.0)) if p.exists() else 0.0


def _add_spend(user_id: str, usd: float, model: str, usage: dict, now: datetime) -> None:
    p = _ledger(user_id, timeutil.local_date(now).isoformat())
    with files.UserLock(p.parent.parent):
        d = files.read_json(p) if p.exists() else {"usd": 0.0, "calls": 0, "input": 0, "output": 0, "by_model": {}}
        d["usd"] = round(d["usd"] + usd, 6)
        d["calls"] += 1
        d["input"] += usage.get("input", 0)
        d["output"] += usage.get("output", 0)
        d["by_model"][model] = round(d["by_model"].get(model, 0.0) + usd, 6)
        p.parent.mkdir(parents=True, exist_ok=True)
        files.write_json(p, d)


def budget(user_id: str) -> float:
    return float(config.get("llm_tasks", "daily_budget_usd", default=1.0, user_dir=user_root(user_id)))


# ---------------------------------------------------------------- one round
def _eligible(user_id: str, now: datetime, force: bool = False, kinds: list[str] | None = None) -> list:
    """Tasks the server may take: by the executors setting, or — force (the owner ran `--now`) — every waiting
    one; of `kinds` when given. One given back by the server with a reason is left for the client."""
    tp = queue.TaskPaths.for_user(user_id)
    out = []
    for t in sorted(queue._open_tasks(tp), key=lambda t: (timeutil.to_utc(t.created_at), t.id)):
        w = timedelta(0) if force else wait_before(t.kind)
        if t.status != "waiting" or w is None or (t.error or "").startswith(SERVER_NOTE):
            continue
        if kinds and t.kind not in kinds:
            continue
        if timeutil.to_utc(t.created_at) + w <= now:
            out.append(t)
    return out


def _call(p, t, model: str, effort: str, extra: str | None = None):
    instructions = t.instructions + (f"\n\n{extra}" if extra else "")
    return p.run(model, instructions, t.input, t.output_schema, effort)


def work(user_id: str, limit: int = 20, now: datetime | None = None, provider: str | None = None,
         force: bool = False, kinds: list[str] | None = None) -> WorkOut:
    from kb import trace
    name = provider or provider_name()
    out = WorkOut(user=user_id, provider=name)
    if not name:
        out.stopped = "no provider"
        return out
    p = providers.get(name)
    now = now or timeutil.now_utc()
    cap, max_calls = budget(user_id), call_cap(user_id)
    for t in _eligible(user_id, now, force, kinds)[:limit]:
        left = cap - spent(user_id, now)
        if left <= 0 and name not in FREE:
            out.stopped = "budget"
            break
        if calls_today(user_id, now) >= max_calls:
            out.stopped = "call cap"
            break
        claimed = queue.claim(user_id, task_ids=[t.id], limit=1, executor="server")
        if not claimed:
            continue                                         # taken meanwhile
        t = claimed[0]
        model, effort = model_for(t.kind, name)
        with trace.step("tasks", f"server executor: {t.kind} task", task_id=t.id, model=model) as st:
            try:
                r = _call(p, t, model, effort)
                usd = 0.0 if name in FREE else cost(r.model, r.usage)
                _add_spend(user_id, usd, r.model, r.usage, now)
                out.calls += 1
                out.spent_usd += usd
                try:
                    queue.submit(user_id, t.id, r.data, model=r.model, usage=r.usage)
                except KbError as e:
                    if e.code != "validation":
                        raise
                    r2 = _call(p, t, model, effort, "Your previous result was rejected: " + e.message[:1500]
                               + "\nReturn a corrected result.")
                    usd = 0.0 if name in FREE else cost(r2.model, r2.usage)
                    _add_spend(user_id, usd, r2.model, r2.usage, now)
                    out.calls += 1
                    out.spent_usd += usd
                    queue.submit(user_id, t.id, r2.data, model=r2.model,
                                 usage={k: r.usage.get(k, 0) + r2.usage.get(k, 0) for k in ("input", "output")})
                    out.repaired += 1
                out.done += 1
                st["summary"] = f"done by {r.model}"
            except providers.RateLimited as e:
                _give_back(user_id, t.id, None)
                out.given_back.append(f"{t.id}: {e}")
                out.stopped = "rate limited"
                st["summary"] = str(e)
                break
            except (providers.ProviderError, KbError) as e:
                msg = e.message if isinstance(e, KbError) else str(e)
                retry = isinstance(e, providers.ProviderError) and e.retry
                _give_back(user_id, t.id, None if retry else f"{SERVER_NOTE} {msg}")
                out.given_back.append(f"{t.id}: {msg}"[:300])
                st["summary"] = f"given back: {msg}"[:200]
                log.warning("server executor gave a task back", user=user_id, task=t.id, kind=t.kind, error=msg[:300])
    out.spent_usd = round(out.spent_usd, 6)
    out.budget_left_usd = round(max(cap - spent(user_id, now), 0.0), 6)
    return out


def work_until_empty(user_id: str, provider: str | None = None, kinds: list[str] | None = None, force: bool = True,
                     max_rounds: int = 50, limit: int = 20) -> WorkOut:
    """Rounds of work until no task is left that this run may take (each step's follow-ups included), or a stop
    (budget, call cap, rate limit), or max_rounds."""
    total = WorkOut(user=user_id, provider=provider or provider_name())
    for _ in range(max_rounds):
        r = work(user_id, limit, provider=provider, force=force, kinds=kinds)
        total.done += r.done
        total.repaired += r.repaired
        total.calls += r.calls
        total.given_back += r.given_back
        total.spent_usd = round(total.spent_usd + r.spent_usd, 6)
        total.budget_left_usd = r.budget_left_usd
        if r.stopped or r.done == 0:                         # nothing more this run can do
            total.stopped = r.stopped
            break
    return total


def _give_back(user_id: str, task_id: str, note: str | None) -> None:
    try:
        queue.release(user_id, task_id, note)
    except KbError:
        pass                                                  # submitted or expired meanwhile


def work_all() -> dict[str, str]:
    from kb.jobs.scheduler import users
    res = {}
    for u in users():
        try:
            r = work(u)
            res[u] = f"{r.done} done" + (f", stopped: {r.stopped}" if r.stopped and r.stopped != "no provider" else "")
        except Exception as e:                                # one user's failure never stops the others
            res[u] = f"failed: {type(e).__name__}"
            log.error("server executor failed", user=u, error=f"{type(e).__name__}: {e}")
    return res
