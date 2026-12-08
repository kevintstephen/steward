"""A `Model` for any OpenAI-compatible `/chat/completions` endpoint, OpenRouter by default.

The agent loop keeps its history in the Anthropic Messages format (see `steward.agent.model`).
On each call this adapter translates that history into Chat Completions messages (`tool_calls`
on assistant turns, one `role: tool` message per result) and the tool schemas into function
tools, posts them with `urllib`, and translates the reply back into Anthropic-shaped blocks
(plain dicts, as `ScriptedModel` returns), so the loop, tracing and grading work unchanged.

Reasoning that OpenRouter returns as `reasoning_details` is kept in an extra assistant block
and sent back with that turn, which some models need to continue a tool-calling turn. Usage
maps to the loop's token kinds; cached prompt tokens are split out of the input count, and
OpenRouter's `usage.cost` (USD) is passed on as `usage["cost_usd"]` when the endpoint reports it.

`provider` picks the request's dialect. OpenRouter ("openrouter") gets `usage.include`,
`reasoning.effort` and its attribution headers; Google AI Studio ("google-ai") gets the plain
OpenAI field `reasoning_effort` and none of OpenRouter's fields. Gemini's thought signatures
(`extra_content` on a tool call) are kept on the tool-use block and sent back with it.

429 and 5xx answers and network errors are retried with backoff, at most `MAX_RETRIES` times.
`ModelAPIError` names the host and status only; it never holds the key or the headers.
"""

from __future__ import annotations

import http.client
import json
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

from pydantic_core import to_jsonable_python

from steward.agent.model import ModelTurn, ToolCall

DEFAULT_BASE_URL = "https://openrouter.ai/api/v1"
GOOGLE_AI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai/"
OPENROUTER = "openrouter"
GOOGLE_AI = "google-ai"
DEFAULT_MAX_TOKENS = 16_000
DEFAULT_TIMEOUT_SECONDS = 180.0
MAX_RETRIES = 3
REASONING_BLOCK = "openai_reasoning"  # assistant block holding `reasoning_details`
# OpenRouter's app attribution headers; generic, so no person or project is named.
ATTRIBUTION = {"HTTP-Referer": "steward", "X-Title": "steward"}

_FINISH_REASONS = {
    "tool_calls": "tool_use",
    "function_call": "tool_use",
    "stop": "end_turn",
    "length": "max_tokens",
    "content_filter": "refusal",
}

# (url, body, headers, timeout) -> (HTTP status, response body). Raises OSError when unreachable.
Transport = Callable[[str, bytes, dict[str, str], float], tuple[int, bytes]]


class ModelAPIError(RuntimeError):
    """The endpoint refused a request, or could not be reached after the retries.

    `detail` holds the endpoint's own error message (key removed), for logs; the message
    itself names the host and status only.
    """

    def __init__(self, host: str, status: int | None, detail: str = "") -> None:
        self.host = host
        self.status = status
        self.detail = detail
        where = f"returned HTTP {status}" if status is not None else "could not be reached"
        super().__init__(f"{host} {where}")


def urllib_transport(
    url: str, body: bytes, headers: dict[str, str], timeout: float
) -> tuple[int, bytes]:
    """POST `body` with the standard library; an HTTP error status is returned, not raised."""
    request = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as e:
        try:
            return e.code, e.read()
        except (OSError, http.client.HTTPException):
            return e.code, b""


class OpenAICompatModel:
    """Chat Completions with tools, reasoning effort, retries and provider-reported cost."""

    def __init__(
        self,
        model: str,
        api_key: str,
        base_url: str = DEFAULT_BASE_URL,
        max_tokens: int = DEFAULT_MAX_TOKENS,
        reasoning_effort: str | None = None,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        transport: Transport | None = None,
        retry_backoff: float = 2.0,
        provider: str = OPENROUTER,
    ) -> None:
        if provider not in (OPENROUTER, GOOGLE_AI):
            raise ValueError(f"unknown provider {provider!r}")
        self.name = model
        self.provider = provider
        self.base_url = base_url.rstrip("/")
        self.host = urlsplit(self.base_url).hostname or "the model endpoint"
        self.max_tokens = max_tokens
        self.reasoning_effort = reasoning_effort
        self.timeout = timeout
        self.retry_backoff = retry_backoff
        self._transport = transport or urllib_transport
        self._key = api_key

    def respond(
        self, system: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]]
    ) -> ModelTurn:
        body: dict[str, Any] = {
            "model": self.name,
            "messages": to_openai_messages(system, messages),
            "max_tokens": self.max_tokens,
        }
        if self.provider == OPENROUTER:
            body["usage"] = {"include": True}
        if tools:
            body["tools"] = to_openai_tools(tools)
        if self.reasoning_effort and self.provider == OPENROUTER:
            body["reasoning"] = {"effort": self.reasoning_effort}
        elif self.reasoning_effort:
            body["reasoning_effort"] = self.reasoning_effort
        return from_openai_response(self._post(body), self.name)

    def _post(self, body: dict[str, Any]) -> dict[str, Any]:
        url = self.base_url + "/chat/completions"
        data = json.dumps(body).encode()
        headers = {
            "Authorization": f"Bearer {self._key}",
            "Content-Type": "application/json",
            "User-Agent": "steward",
            **(ATTRIBUTION if self.provider == OPENROUTER else {}),
        }
        for attempt in range(MAX_RETRIES + 1):
            last = attempt == MAX_RETRIES
            try:
                status, raw = self._transport(url, data, headers, self.timeout)
            except (OSError, http.client.HTTPException) as e:
                if last:
                    # Only the exception's type: its text could quote the request.
                    raise ModelAPIError(self.host, None, type(e).__name__) from None
                self._wait(attempt)
                continue
            parsed = _json(raw)
            if status == 200 and isinstance(parsed, dict) and "choices" in parsed:
                return parsed
            # OpenRouter can answer 200 with an error object when the upstream provider fails.
            if status == 200 and isinstance(parsed, dict) and isinstance(parsed.get("error"), dict):
                code = parsed["error"].get("code")
                status = code if isinstance(code, int) else 502
            elif status == 200:
                status = 502
            if (status == 429 or status >= 500) and not last:
                self._wait(attempt)
                continue
            raise ModelAPIError(self.host, status, self._detail(parsed, raw))
        raise AssertionError("unreachable")

    def _wait(self, attempt: int) -> None:
        time.sleep(min(self.retry_backoff * 2**attempt, 30.0))

    def _detail(self, parsed: Any, raw: bytes) -> str:
        error = parsed.get("error", parsed) if isinstance(parsed, dict) else parsed
        message = error.get("message", error) if isinstance(error, dict) else error
        if message is None:
            message = raw.decode("utf-8", "replace")
        text = message if isinstance(message, str) else json.dumps(message)
        # Never let a key echoed back by the endpoint reach a log, trace or report.
        return text[:300].replace(self._key, "[key]") if self._key else text[:300]


def _json(raw: bytes) -> Any:
    try:
        return json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        return None


def to_openai_messages(system: str, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Anthropic-format history (dicts or SDK blocks) as Chat Completions messages."""
    out: list[dict[str, Any]] = [{"role": "system", "content": system}]
    for message in messages:
        role, content = message["role"], message["content"]
        if isinstance(content, str):
            out.append({"role": role, "content": content})
        elif role == "assistant":
            out.append(_assistant_message([_block(b) for b in content]))
        else:
            out.extend(_user_messages([_block(b) for b in content]))
    return out


def _block(block: Any) -> dict[str, Any]:
    return block if isinstance(block, dict) else to_jsonable_python(block)


def _assistant_message(blocks: list[dict[str, Any]]) -> dict[str, Any]:
    # Claude's thinking blocks have no Chat Completions form and are dropped.
    text = "".join(b.get("text", "") for b in blocks if b.get("type") == "text")
    calls = [
        {
            "id": b["id"],
            "type": "function",
            "function": {"name": b["name"], "arguments": json.dumps(b.get("input") or {})},
            **({"extra_content": b["extra_content"]} if b.get("extra_content") else {}),
        }
        for b in blocks
        if b.get("type") == "tool_use"
    ]
    details = [d for b in blocks if b.get("type") == REASONING_BLOCK for d in b["details"]]
    out: dict[str, Any] = {"role": "assistant", "content": text}
    if calls:
        out = {"role": "assistant", "content": text or None, "tool_calls": calls}
    if details:
        out["reasoning_details"] = details
    return out


def _user_messages(blocks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    # Tool results must directly follow the assistant turn that called the tools.
    out: list[dict[str, Any]] = []
    for b in blocks:
        if b.get("type") == "tool_result":
            content = _result_text(b.get("content", ""))
            if b.get("is_error"):
                content = f"Error: {content}"
            out.append({"role": "tool", "tool_call_id": b["tool_use_id"], "content": content})
    texts = [b.get("text", "") for b in blocks if b.get("type") == "text"]
    if texts:
        out.append({"role": "user", "content": "\n\n".join(texts)})
    return out


def _result_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(_block(b).get("text", "") for b in content)
    return json.dumps(content)


def to_openai_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Anthropic tool schemas as Chat Completions function tools, with `$ref`s inlined."""
    return [
        {
            "type": "function",
            "function": {
                "name": t["name"],
                "description": t.get("description", ""),
                "parameters": inline_refs(t["input_schema"]),
            },
        }
        for t in tools
    ]


def inline_refs(schema: dict[str, Any]) -> dict[str, Any]:
    """`schema` with local `#/$defs/...` references replaced by their definitions.

    Pydantic puts nested models in `$defs`; not every provider behind OpenRouter resolves
    references. A recursive definition can't be inlined, so such a schema is returned as is.
    """
    defs = schema.get("$defs") or schema.get("definitions") or {}
    if not defs:
        return schema

    def expand(node: Any, seen: tuple[str, ...]) -> Any:
        if isinstance(node, list):
            return [expand(v, seen) for v in node]
        if not isinstance(node, dict):
            return node
        ref = node.get("$ref")
        if isinstance(ref, str) and ref.startswith(("#/$defs/", "#/definitions/")):
            name = ref.rsplit("/", 1)[1]
            if name in seen or name not in defs:
                raise _Recursive
            rest = {k: v for k, v in node.items() if k != "$ref"}
            return {**expand(defs[name], (*seen, name)), **expand(rest, seen)}
        return {k: expand(v, seen) for k, v in node.items() if k not in ("$defs", "definitions")}

    try:
        return expand(schema, ())
    except _Recursive:
        return schema


class _Recursive(Exception):
    pass


def from_openai_response(data: dict[str, Any], requested_model: str) -> ModelTurn:
    """A Chat Completions response as a `ModelTurn` with Anthropic-shaped content."""
    choice = (data.get("choices") or [{}])[0]
    message = choice.get("message") or {}
    text = _response_text(message.get("content"))
    refusal = message.get("refusal")
    if refusal and not text:
        text = str(refusal)
    content: list[dict[str, Any]] = []
    if message.get("reasoning_details"):
        content.append({"type": REASONING_BLOCK, "details": list(message["reasoning_details"])})
    if text:
        content.append({"type": "text", "text": text})
    calls = []
    for call in message.get("tool_calls") or []:
        function = call.get("function") or {}
        name = function.get("name") or ""
        call_id = call.get("id") or f"call_{uuid.uuid4().hex[:12]}"
        args = _arguments(function.get("arguments"))
        block = {"type": "tool_use", "id": call_id, "name": name, "input": args or {}}
        if call.get("extra_content"):
            # Gemini's thought signature; the next request must carry it back on this call.
            block["extra_content"] = call["extra_content"]
        content.append(block)
        if args is None:
            # Not run: the toolbox answers an unknown name with an error result the model can
            # read, so it can resend the call instead of running a tool on default arguments.
            name = f"{name} (not run: its arguments were not valid JSON; resend the call)"
        calls.append(ToolCall(call_id, name, args or {}))

    stop = _FINISH_REASONS.get(choice.get("finish_reason") or "", "end_turn")
    if refusal and not calls:
        stop = "refusal"
    if calls and stop == "end_turn":
        # Some providers report "stop" on a tool-calling turn; the calls are what matter.
        stop = "tool_use"
    return ModelTurn(
        content=content,
        tool_calls=calls,
        text=text,
        stop_reason=stop,
        model=data.get("model") or requested_model,
        usage=usage_of(data.get("usage") or {}),
    )


def usage_of(usage: dict[str, Any]) -> dict[str, Any]:
    """Chat Completions usage as the loop's token kinds, plus `cost_usd` when reported.

    `prompt_tokens` includes cached tokens, while the loop's `input_tokens` (Anthropic's
    meaning) does not, so cache reads and writes are taken out of it.
    """
    details = usage.get("prompt_tokens_details") or {}
    cache_read = int(details.get("cached_tokens") or 0)
    cache_write = int(details.get("cache_write_tokens") or 0)
    prompt = int(usage.get("prompt_tokens") or 0)
    out: dict[str, Any] = {
        "input_tokens": max(prompt - cache_read - cache_write, 0),
        "output_tokens": int(usage.get("completion_tokens") or 0),
        "cache_read_input_tokens": cache_read,
        "cache_creation_input_tokens": cache_write,
    }
    cost = usage.get("cost")
    if isinstance(cost, int | float) and not isinstance(cost, bool):
        out["cost_usd"] = float(cost)
    return out


def _response_text(content: Any) -> str:
    if isinstance(content, list):
        return "".join(p.get("text", "") for p in content if isinstance(p, dict))
    return content or ""


def _arguments(raw: Any) -> dict[str, Any] | None:
    """Parsed tool arguments; None when they are not a JSON object."""
    if isinstance(raw, dict):
        return raw
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return {}
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return parsed if isinstance(parsed, dict) else None
