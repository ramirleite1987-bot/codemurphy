"""OpenAI Chat Completions compatible, OpenRouter, OpenCode Go, and Anthropic Messages providers."""
from dataclasses import dataclass
import json
import os
import uuid

from . import __version__
from .http import RequestError, json_request


# Statuses that usually mean a busy or briefly broken provider: one more try often succeeds.
RETRYABLE_STATUSES = frozenset({429, 500, 502, 503, 504})
# Statuses of a request that is too large, or whose answer took too long to write.
_TOO_MUCH_STATUSES = frozenset({413, 504})
EMPTY_RESPONSE_ERROR = ("Model returned no answer: its output tokens went to reasoning "
                        "(provider reported an empty response); use a non-reasoning model or more output tokens")
TIMEOUT_ERROR = "The provider did not answer within the timeout"
# The refusals http.py recognizes: each one is fixed in a different place, and causes.py explains them to the person.
_REFUSALS = {"no_plan": "the account has no active plan for this model",
             "region": "the account does not allow the region that hosts this model",
             "firewall": "a firewall in front of the provider blocked the request"}


# OpenCode Go requires it, and some firewalls block the name that Python sends by default.
USER_AGENT = f"codemurphy/{__version__}"
# OpenCode Go requires a stable session ID per conversation, to route it and reuse the prompt cache. The batches of
# one review share their instructions, so the whole process is one session. Random: it says nothing about the repository.
SESSION_ID = f"codemurphy-{uuid.uuid4().hex}"


class ModelError(RuntimeError):
    def __init__(self, message, *, retryable=False, status=None, retry_after=None, too_much=False):
        super().__init__(message)
        self.retryable = retryable
        self.status = status
        self.retry_after = retry_after
        # The model had no answer to a request of this size: a smaller one may get it.
        self.too_much = too_much


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: str


@dataclass(frozen=True)
class Reply:
    content: str
    input_tokens: int | None
    output_tokens: int | None
    resolved_model: str | None = None
    billed_usd: float | None = None
    stop_reason: str | None = None
    tool_calls: tuple[ToolCall, ...] = ()
    # The assistant turn as the provider sent it, to replay in the next request of a conversation.
    message: dict | None = None


# DeepSeek rejects a tool conversation without its reasoning_content; OpenRouter and Cline use the other two names.
_REPLAYED = ("content", "tool_calls", "reasoning_content", "reasoning", "reasoning_details")


def read_object(text):
    """The JSON object of an answer. Not every provider takes response_format (the DeepSeek models of OpenCode Go refuse
    it), and without it a model may write a code fence or a sentence around the object."""
    return json.loads(text[text.find("{"):text.rfind("}") + 1])


def _tokens(value):
    return value if type(value) is int and 0 <= value <= 100_000_000 else None


def _charge(value):
    return float(value) if type(value) in (int, float) and 0 <= value <= 1_000_000_000 else None


def _anthropic_messages(messages):
    """Tool results are user content there, and all results of one turn belong in the same message."""
    result = []
    for item in messages:
        role = "assistant" if item["role"] == "assistant" else "user"
        if item["role"] == "assistant":
            blocks = item["message"]["content"]
        elif item["role"] == "tool":
            blocks = [{"type": "tool_result", "tool_use_id": item["id"], "content": item["content"]}]
        else:
            blocks = [{"type": "text", "text": item["content"]}]
        if result and result[-1]["role"] == role:
            result[-1]["content"] = result[-1]["content"] + blocks
        else:
            result.append({"role": role, "content": blocks})
    # Every turn repeats the conversation so far: mark its end so the next turn reads it from the prompt cache.
    if result and result[-1]["content"]:
        last = result[-1]["content"]
        result[-1]["content"] = last[:-1] + [{**last[-1], "cache_control": {"type": "ephemeral"}}]
    return result


def _openai_messages(messages):
    result = []
    for item in messages:
        role = item["role"]
        if role == "assistant":
            result.append({"role": "assistant", **item["message"]})
        elif role == "tool":
            result.append({"role": "tool", "tool_call_id": item["id"], "content": item["content"]})
        elif result and result[-1]["role"] == "user":
            result[-1] = {"role": "user", "content": result[-1]["content"] + "\n\n" + item["content"]}
        else:
            result.append({"role": "user", "content": item["content"]})
    return result


def _tool_calls(rows, anthropic):
    if anthropic:
        calls = [(x["id"], x["name"], json.dumps(x["input"])) for x in rows if x.get("type") == "tool_use"]
    else:
        calls = [(x["id"], x["function"]["name"], x["function"].get("arguments") or "{}") for x in rows or ()]
    if any(not isinstance(value, str) for call in calls for value in call) or any(
            not call[0] or not call[1] for call in calls):
        raise TypeError
    return tuple(ToolCall(*call) for call in calls)


def call(model, system, data, timeout, *, schema=None, key=None, tools=None):
    """One request. `key` replaces the credential of the environment (the panel holds its own).

    With `tools`, `data` is the conversation so far: user texts, replies (their `message`) and tool results.
    """
    key = key or (os.environ.get(model.api_key_env) if model.api_key_env else None)
    if model.api_key_env and not key:
        raise ModelError(f"Missing environment variable {model.api_key_env}")
    headers = {"Content-Type": "application/json", "Accept": "application/json", "User-Agent": USER_AGENT}
    payload = {"model": model.model, model.token_parameter: model.max_output_tokens,
               "messages": [{"role": "user", "content": data}] if tools is None else
                           (_anthropic_messages if model.provider == "anthropic" else _openai_messages)(data)}
    if model.temperature is not None:
        payload["temperature"] = model.temperature
    anthropic = model.provider == "anthropic"
    if anthropic:
        headers["anthropic-version"] = "2023-06-01"
        if key:
            headers["x-api-key"] = key
        payload["system"] = system
        if tools is not None:
            payload["tools"] = [{"name": t["name"], "description": t["description"],
                                 "input_schema": t["parameters"]} for t in tools]
        path = "/messages"
    else:
        if key:
            headers["Authorization"] = "Bearer " + key
        if model.provider == "cline":
            # Without it the Cline API answers non-streaming requests in its own shape.
            headers["X-Response-Format"] = "openai"
        if model.provider == "opencode-go":
            headers["x-opencode-session"] = SESSION_ID
        payload["messages"].insert(0, {"role": "system", "content": system})
        if tools is not None:
            # The answer arrives as the arguments of a tool, so response_format does not apply.
            payload["tools"] = [{"type": "function", "function": t} for t in tools]
        elif model.json_schema:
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
                # A tool conversation is the exception: some models need their reasoning back on the next turn.
                payload["reasoning"] = {"effort": model.reasoning_effort, "exclude": tools is None}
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
            raise ModelError(EMPTY_RESPONSE_ERROR, too_much=True) from None
        text = TIMEOUT_ERROR if exc.reason == "timeout" else str(exc)
        if refusal := _REFUSALS.get(exc.reason):
            text += f": {refusal}"
        raise ModelError(text, retryable=exc.status in RETRYABLE_STATUSES, status=exc.status, retry_after=exc.retry_after,
                         too_much=exc.reason == "timeout" or exc.status in _TOO_MUCH_STATUSES) from None
    try:
        usage = result.get("usage") or {}
        calls, message = (), None
        if anthropic:
            content = "\n".join(c["text"] for c in result["content"] if c.get("type") == "text")
            base = _tokens(usage.get("input_tokens"))
            cached = [_tokens(0 if usage.get(k) is None else usage.get(k))
                      for k in ("cache_creation_input_tokens", "cache_read_input_tokens")]
            in_tokens = base + sum(cached) if base is not None and None not in cached else None
            out_tokens = _tokens(usage.get("output_tokens"))
            reason = result.get("stop_reason")
            if tools is not None:
                calls, message = _tool_calls(result["content"], True), {"content": result["content"]}
        else:
            choice = result["choices"][0]
            content = choice["message"].get("content")
            reason = choice.get("finish_reason")
            if tools is not None:
                calls = _tool_calls(choice["message"].get("tool_calls"), False)
                message = {"content": "", **{name: choice["message"][name] for name in _REPLAYED
                                             if choice["message"].get(name)}}
            in_tokens = _tokens(usage.get("prompt_tokens"))
            out_tokens = _tokens(usage.get("completion_tokens"))
        stop = ("output_limit" if reason in ("max_tokens", "length") else
                "refused" if reason in ("refusal", "content_filter") else None)
        if stop:
            content, calls = "", ()
        resolved = result.get("model")
        if not isinstance(resolved, str) or not 0 < len(resolved) <= 180:
            resolved = None
        charge = _charge(usage.get("cost")) if model.provider == "openrouter" else None
        return Reply(content if isinstance(content, str) else "", in_tokens, out_tokens, resolved, charge, stop,
                     calls, message)
    except (AttributeError, IndexError, KeyError, TypeError):
        raise ModelError("Unrecognized provider response") from None
