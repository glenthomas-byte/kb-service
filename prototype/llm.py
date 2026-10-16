"""Groq chat client with strict JSON-schema outputs, rate-limit handling and usage logging."""
import json
import os
import re
import time
from datetime import datetime, timezone

import httpx

import config
import kbtrace

API_URL = "https://api.groq.com/openai/v1/chat/completions"


class LLMError(Exception):
    pass


class DailyLimit(Exception):
    pass


class NetworkDown(Exception):
    pass


def load_prompt(name: str) -> tuple[str, dict]:
    """Return (body, front_matter) for prompts/<name>.md."""
    raw = (config.PROMPTS_DIR / f"{name}.md").read_text()
    meta = {}
    if raw.startswith("---"):
        _, fm, raw = raw.split("---", 2)
        for line in fm.strip().splitlines():
            k, _, v = line.partition(":")
            meta[k.strip()] = v.strip()
    return raw.strip(), meta


def render(template: str, **values) -> str:
    out = template
    for k, v in values.items():
        out = out.replace("{{" + k + "}}", str(v))
    return out


def _log_usage(record: dict) -> None:
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    with open(config.DATA_DIR / "usage.jsonl", "a") as f:
        f.write(json.dumps(record) + "\n")


def _post(model: str, task: str, messages: list, schema_name: str, schema: dict) -> dict:
    body = {
        "model": model,
        "messages": messages,
        "temperature": 0.2,
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": schema_name, "strict": True, "schema": schema},
        },
    }
    body["max_completion_tokens"] = 16384
    if model.startswith("openai/gpt-oss"):
        body["reasoning_effort"] = config.REASONING_EFFORT.get(task, "low")
    headers = {"Authorization": f"Bearer {os.environ['GROQ_API_KEY']}"}
    net_failures = 0
    for attempt in range(12):
        try:
            r = httpx.post(API_URL, json=body, headers=headers, timeout=180)
        except httpx.TransportError as e:  # network drop / laptop sleep: wait up to ~5 min
            net_failures += 1
            kbtrace.note(f"{model}: network error ({type(e).__name__}), retry {net_failures} in 30 s")
            if net_failures > 10:
                raise NetworkDown(str(e))
            time.sleep(30)
            continue
        if r.status_code == 400 and "json_validate_failed" in r.text and body.get("reasoning_effort") != "low":
            body["reasoning_effort"] = "low"  # output truncated by reasoning; leave more room for the answer
            kbtrace.note(f"{model}: output truncated (json_validate_failed); retrying with reasoning_effort=low")
            continue
        if r.status_code == 429:
            msg = r.text
            if "per day" in msg or "TPD" in msg or "RPD" in msg:
                kbtrace.note(f"{model}: daily limit reached")
                raise DailyLimit(f"{model}: {msg[:200]}")
            wait = float(r.headers.get("retry-after", "0") or 0)
            m = re.search(r"try again in ([\d.]+)(ms|s|m)", msg)
            if m:
                n, unit = float(m.group(1)), m.group(2)
                wait = max(wait, n / 1000 if unit == "ms" else n * 60 if unit == "m" else n)
            wait = min(max(wait, 2.0) + 0.5, 120)
            kbtrace.note(f"{model}: rate limited (429); waiting {wait:.1f} s")
            time.sleep(wait)
            continue
        if r.status_code >= 500:
            kbtrace.note(f"{model}: HTTP {r.status_code}; retrying")
            time.sleep(2 * (attempt + 1))
            continue
        if r.status_code != 200:
            raise LLMError(f"{model} HTTP {r.status_code}: {r.text[:500]}")
        return r.json()
    raise LLMError(f"{model}: gave up after retries")


def structured_call(task: str, prompt: str, schema_name: str, schema: dict,
                    prompt_meta: dict | None = None, context: dict | None = None) -> tuple[dict, dict]:
    """Call the task's model (with fallbacks); return (parsed_json, meta)."""
    with kbtrace.step("llm", f"{task} ({schema_name})", models=config.MODELS[task],
                      prompt_version=(prompt_meta or {}).get("version"),
                      reasoning_effort=config.REASONING_EFFORT.get(task), prompt_chars=len(prompt)) as st:
        out, meta, usage, raw = _structured_call(task, prompt, schema_name, schema, prompt_meta, context)
        st["output"] = {"model": meta["model"], "tokens": meta["tokens"],
                        "prompt_tokens": usage.get("prompt_tokens"), "completion_tokens": usage.get("completion_tokens"),
                        "reasoning_tokens": (usage.get("completion_tokens_details") or {}).get("reasoning_tokens"),
                        "prompt": prompt, "response": out, "raw_response": raw}
        st["summary"] = f"{meta['model']} · {meta['tokens']} tokens"
        return out, meta


def _structured_call(task, prompt, schema_name, schema, prompt_meta, context):
    messages = [{"role": "user", "content": prompt}]
    last_err = None
    for model in config.MODELS[task]:
        for parse_try in range(2):
            try:
                resp = _post(model, task, messages, schema_name, schema)
            except DailyLimit as e:
                last_err = e
                kbtrace.note(f"falling back from {model}")
                break  # next model
            usage = resp.get("usage", {})
            _log_usage({
                "ts": datetime.now(timezone.utc).isoformat(),
                "task": task, "model": model,
                "prompt_version": (prompt_meta or {}).get("version"),
                "prompt_tokens": usage.get("prompt_tokens"),
                "completion_tokens": usage.get("completion_tokens"),
                "reasoning_tokens": (usage.get("completion_tokens_details") or {}).get("reasoning_tokens"),
                **(context or {}),
            })
            content = resp["choices"][0]["message"].get("content") or ""
            try:
                return json.loads(content), {
                    "model": model,
                    "prompt_version": (prompt_meta or {}).get("version"),
                    "tokens": usage.get("total_tokens"),
                }, usage, content
            except json.JSONDecodeError as e:
                last_err = e
                kbtrace.note(f"{model}: response was not valid JSON; retrying")
                continue
    raise LLMError(f"{task}: all models failed: {last_err}")
