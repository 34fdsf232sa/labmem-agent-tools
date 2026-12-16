"""Count AGX client tool calls from explicit request history."""

from collections.abc import Iterator


LOCAL_TOOL_CALL_LIMIT = 150


def _objects(value: object) -> Iterator[dict]:
    if isinstance(value, list):
        for item in value:
            if isinstance(item, dict):
                yield item


def _token(value: object) -> str:
    return value.strip().lower() if isinstance(value, str) else ""


def _is_named_call(call: object) -> bool:
    if not isinstance(call, dict):
        return False
    name = call.get("name")
    return isinstance(name, str) and bool(name.strip())


def _count_openai_chat(body: dict) -> int:
    used = 0
    for message in _objects(body.get("messages")):
        if _token(message.get("role")) != "assistant":
            continue
        calls = message.get("tool_calls")
        if isinstance(calls, list):
            for call in _objects(calls):
                kind = _token(call.get("type", "function"))
                if kind in ("function", "custom") and _is_named_call(call.get(kind)):
                    used += 1
        elif _is_named_call(message.get("function_call")):
            used += 1
    return used


def _count_anthropic(body: dict) -> int:
    return sum(
        1
        for message in _objects(body.get("messages"))
        if _token(message.get("role")) == "assistant"
        for block in _objects(message.get("content"))
        if _token(block.get("type")) == "tool_use" and _is_named_call(block)
    )


def _count_responses(body: dict) -> int:
    return sum(
        1
        for item in _objects(body.get("input"))
        if _token(item.get("type")) == "function_call"
        and _token(item.get("role", "assistant")) == "assistant"
        and _is_named_call(item)
    )


def _count_gemini(body: dict) -> int:
    return sum(
        1
        for content in _objects(body.get("contents"))
        if _token(content.get("role")) == "model"
        for part in _objects(content.get("parts"))
        if not part.get("thought")
        and _is_named_call(part.get("functionCall") or part.get("function_call"))
    )


_HISTORY_COUNTERS = {
    "openai": _count_openai_chat,
    "openai_chat": _count_openai_chat,
    "anthropic": _count_anthropic,
    "responses": _count_responses,
    "openai_responses": _count_responses,
    "gemini": _count_gemini,
    "vertex": _count_gemini,
}


def tool_budget(body: dict, protocol: str, limit: int = LOCAL_TOOL_CALL_LIMIT) -> dict[str, int]:
    """Return the local limit, observed history count, and available call slots.

    ``limit`` is a trusted local integer clipped to 0–150. ``used`` reflects all
    explicit history calls, including those above the limit. Each listed call
    spends one slot, including parallel calls. Empty or fresh histories start
    at zero. Google Web's built-in tools have a separate budget.
    """
    if isinstance(limit, bool) or not isinstance(limit, int):
        raise TypeError("tool budget limit must be an integer")
    count_history = _HISTORY_COUNTERS.get(_token(protocol))
    if count_history is None:
        raise ValueError(f"unsupported tool history protocol: {protocol!r}")

    limit = max(0, min(limit, LOCAL_TOOL_CALL_LIMIT))
    used = count_history(body)
    return {"limit": limit, "used": used, "remaining": max(0, limit - used)}
