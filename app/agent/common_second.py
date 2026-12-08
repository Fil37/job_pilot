"""SECOND_READER (user decision 2026-12-08, option 3: « HelloWork comme référence quand je colle une revue, un second
lecteur qui surveille tout le reste »): Claude Haiku reads a few offers each week with the same instructions as DeepSeek,
so the two readings can be compared. Called through the official Anthropic SDK, answered in the shape the socle
LLMClient reads (choices / usage): its budget, cost records and checks stay the same. Same pattern as growth_radar
(SECOND_OPINION, 2026-12-06). Never a fallback for DeepSeek, never another model."""
from __future__ import annotations

import os
import re

from app.agent import RunContext
from app.agent import supervision as sv


def anthropic_transport(api_key: str):
    """Transport for sv.LLMClient: one Messages API call per attempt, no retry here (the LLMClient retries)."""
    import anthropic                                  # only needed when the second reader runs

    client = anthropic.Anthropic(api_key=api_key, max_retries=0)

    def send(url, headers, body, timeout):
        system = "\n".join(m["content"] for m in body["messages"] if m["role"] == "system")
        msgs = [{"role": m["role"], "content": m["content"]} for m in body["messages"] if m["role"] != "system"]
        try:
            r = client.with_options(timeout=timeout).messages.create(
                model=body["model"], max_tokens=body["max_tokens"], system=system, messages=msgs)
        except anthropic.APIStatusError as exc:
            return exc.status_code, str(exc)[:300]
        except anthropic.APITimeoutError:
            raise TimeoutError("anthropic timeout") from None
        except anthropic.APIConnectionError as exc:
            raise ConnectionError(str(exc)[:120]) from None
        if r.stop_reason == "refusal":
            return 200, {"choices": [{"message": {"content": "{}"}}],
                         "usage": {"prompt_tokens": r.usage.input_tokens, "completion_tokens": r.usage.output_tokens}}
        text = "".join(b.text for b in r.content if b.type == "text")
        found = re.search(r"\{.*\}", text, re.S)          # the JSON object, without a ``` fence around it
        return 200, {"choices": [{"message": {"content": found.group(0) if found else text}}],
                     "usage": {"prompt_tokens": r.usage.input_tokens, "completion_tokens": r.usage.output_tokens}}
    return send


def second_reader_key(cfg: dict) -> str:
    return os.environ.get(cfg.get("api_key_env", "ANTHROPIC_API_KEY"), "")


def make_second_llm(ctx: RunContext, agent_id: str, cfg: dict, transport=None) -> "sv.LLMClient":
    """The second reader's client: settings.fit_audit.second_reader, the run Budget, tests inject `transport`
    (ctx.llm_transport). Raises LLMError('misconfiguration') at the first call when the key is missing."""
    key = second_reader_key(cfg)
    provider = {"name": cfg["provider"], "base_url": "https://api.anthropic.com", "chat_path": "/v1/messages",
                "api_key": key, "pricing": cfg.get("pricing_usd_per_million") or {}}
    model = {"model": cfg["model"], "max_tokens": cfg.get("max_tokens", 16000), "temperature": None, "thinking": None}
    send = transport or ctx.llm_transport or (anthropic_transport(key) if key else None)
    client = sv.LLMClient(provider, model, agent_id, timeout=cfg.get("timeout_s", 180), budget=ctx.budget,
                          transport=send)
    ctx.llm_clients.append(client)
    return client
