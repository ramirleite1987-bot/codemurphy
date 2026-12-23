"""OpenAI Chat Completions compatible, OpenRouter, OpenCode Go, and Anthropic Messages providers."""
from dataclasses import dataclass
import os
import uuid

from . import __version__
from .http import RequestError, json_request


# Statuses that usually mean a busy or briefly broken provider: one more try often succeeds.
RETRYABLE_STATUSES = frozenset({429, 500, 502, 503, 504})
EMPTY_RESPONSE_ERROR = ("Model returned no answer: its output tokens went to reasoning "
                        "(provider reported an empty response); use a non-reasoning model or more output tokens")


USER_AGENT = f"codemurphy/{__version__}"
# OpenCode Go requires a stable session ID per conversation, to route it and reuse the prompt cache. The batches of
# one review share their instructions, so the whole process is one session. Random: it says nothing about the repository.
SESSION_ID = f"codemurphy-{uuid.uuid4().hex}"


class ModelError(RuntimeError):
    def __init__(self, message, *, retryable=False):
        super().__init__(message)
        self.retryable = retryable


@dataclass(frozen=True)
class Reply:
    content: str
    input_tokens: int | None
    output_tokens: int | None
    resolved_model: str | None = None
    billed_usd: float | None = None
    stop_reason: str | None = None


def _tokens(value):
    return value if type(value) is int and 0 <= value <= 100_000_000 else None


def _charge(value):
    return float(value) if type(value) in (int, float) and 0 <= value <= 1_000_000_000 else None


def call(model, system, data, timeout, *, schema=None, key=None):
    """One request. `key` replaces the credential of the environment (the panel holds its own)."""
    key = key or (os.environ.get(model.api_key_env) if model.api_key_env else None)
    if model.api_key_env and not key:
        raise ModelError(f"Missing environment variable {model.api_key_env}")
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    payload = {"model": model.model, model.token_parameter: model.max_output_tokens,
               "messages": [{"role": "user", "content": data}]}
    if model.temperature is not None:
        payload["temperature"] = model.temperature
    anthropic = model.provider == "anthropic"
    if anthropic:
        headers["anthropic-version"] = "2023-06-01"
        if key:
            headers["x-api-key"] = key
        payload["system"] = system
        path = "/messages"
    else:
        if key:
            headers["Authorization"] = "Bearer " + key
        if model.provider == "cline":
            # Without it the Cline API answers non-streaming requests in its own shape.
            headers["X-Response-Format"] = "openai"
        if model.provider == "opencode-go":
            headers["User-Agent"] = USER_AGENT
            headers["x-opencode-session"] = SESSION_ID
        payload["messages"].insert(0, {"role": "system", "content": system})
        if model.json_schema:
            if schema is None:
                raise ModelError("A response schema is required for this model")
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "codemurphy", "strict": True, "schema": schema},
            }
        elif model.json_mode:
            payload["response_format"] = {"type": "json_object"}
        if model.provider == "openrouter":
            payload["provider"] = {"zdr": True, "data_collection": "deny", "require_parameters": True}
            if model.reasoning_effort is not None:
                # exclude: the reasoning text is not needed and must not end up in the reply.
                payload["reasoning"] = {"effort": model.reasoning_effort, "exclude": True}
        elif model.reasoning_effort is not None:
            payload["reasoning_effort"] = model.reasoning_effort
        path = "/chat/completions"
    try:
        result = json_request(model.base_url + path, method="POST", headers=headers,
                              body=payload, timeout=timeout)
    except RequestError as exc:
        if exc.reason == "empty_response":
            # The model used its whole output budget (usually on reasoning) and wrote no answer; the same
            # request would do it again, so it is not retried.
            raise ModelError(EMPTY_RESPONSE_ERROR) from None
        raise ModelError(str(exc), retryable=exc.status in RETRYABLE_STATUSES) from None
    try:
        usage = result.get("usage") or {}
        if anthropic:
            content = "\n".join(c["text"] for c in result["content"] if c.get("type") == "text")
            base = _tokens(usage.get("input_tokens"))
            cached = [_tokens(usage.get(k, 0)) for k in ("cache_creation_input_tokens", "cache_read_input_tokens")]
            in_tokens = base + sum(cached) if base is not None and None not in cached else None
            out_tokens = _tokens(usage.get("output_tokens"))
            reason = result.get("stop_reason")
        else:
            choice = result["choices"][0]
            content = choice["message"].get("content")
            reason = choice.get("finish_reason")
            in_tokens = _tokens(usage.get("prompt_tokens"))
            out_tokens = _tokens(usage.get("completion_tokens"))
        stop = ("output_limit" if reason in ("max_tokens", "length") else
                "refused" if reason in ("refusal", "content_filter") else None)
        if stop:
            content = ""
        resolved = result.get("model")
        if not isinstance(resolved, str) or not 0 < len(resolved) <= 180:
            resolved = None
        charge = _charge(usage.get("cost")) if model.provider == "openrouter" else None
        return Reply(content if isinstance(content, str) else "", in_tokens, out_tokens, resolved, charge, stop)
    except (AttributeError, IndexError, KeyError, TypeError):
        raise ModelError("Unrecognized provider response") from None
