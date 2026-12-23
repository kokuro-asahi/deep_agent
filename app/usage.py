from typing import Any, TypedDict


class TokenUsage(TypedDict):
    input_tokens: int
    output_tokens: int
    total_tokens: int
    cached_input_tokens: int | None


def empty_usage() -> TokenUsage:
    return {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0, "cached_input_tokens": None}


def usage_from_messages(messages: list[Any]) -> TokenUsage:
    usage = empty_usage()
    for message in messages:
        add_usage(usage, usage_from_message(message))
    return usage


def usage_from_message(message: Any) -> TokenUsage:
    response_metadata = getattr(message, "response_metadata", None) or {}
    sources = (
        getattr(message, "usage_metadata", None),
        *(_get_value(response_metadata, key) for key in ("token_usage", "usage", "usage_metadata")),
    )
    totals = empty_usage()
    cached_tokens = None
    for source in sources:
        if not source:
            continue
        usage = normalize_usage(source)
        if not _has_token_counts(totals):
            totals = usage
        if cached_tokens is None:
            cached_tokens = usage["cached_input_tokens"]
        if cached_tokens is not None and _has_token_counts(totals):
            break
    totals["cached_input_tokens"] = cached_tokens
    return totals


def normalize_usage(raw_usage: Any) -> TokenUsage:
    if not raw_usage:
        return empty_usage()
    input_tokens = usage_int(
        _get_value(raw_usage, "input_tokens")
        or _get_value(raw_usage, "prompt_tokens")
        or _get_value(raw_usage, "input_token_count")
    )
    output_tokens = usage_int(
        _get_value(raw_usage, "output_tokens")
        or _get_value(raw_usage, "completion_tokens")
        or _get_value(raw_usage, "output_token_count")
    )
    total_tokens = usage_int(
        _get_value(raw_usage, "total_tokens")
        or _get_value(raw_usage, "total_token_count")
        or _get_value(raw_usage, "total")
    )
    return {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "total_tokens": total_tokens or input_tokens + output_tokens,
        "cached_input_tokens": _cached_input_tokens(raw_usage),
    }


def _cached_input_tokens(raw_usage: Any) -> int | None:
    normalized_details = _get_value(raw_usage, "input_token_details")
    candidates = (
        _get_value(raw_usage, "cached_input_tokens"),
        *(_get_value(normalized_details, key) for key in ("cache_read", "priority_cache_read", "flex_cache_read")),
        _get_value(_get_value(raw_usage, "prompt_tokens_details"), "cached_tokens"),
        _get_value(_get_value(raw_usage, "input_tokens_details"), "cached_tokens"),
    )
    for count in candidates:
        if isinstance(count, int) and not isinstance(count, bool) and count >= 0:
            return count
    return None


def _has_token_counts(usage: TokenUsage) -> bool:
    return bool(usage["input_tokens"] or usage["output_tokens"] or usage["total_tokens"])


def has_reported_usage(usage: TokenUsage) -> bool:
    return _has_token_counts(usage) or usage["cached_input_tokens"] is not None


def add_usage(total: TokenUsage, usage: TokenUsage) -> None:
    input_tokens = usage_int(usage.get("input_tokens"))
    output_tokens = usage_int(usage.get("output_tokens"))
    total_tokens = usage_int(usage.get("total_tokens")) or input_tokens + output_tokens
    cached_tokens = usage.get("cached_input_tokens")
    previous_cached_tokens = total["cached_input_tokens"]
    if cached_tokens is not None and (previous_cached_tokens is not None or not _has_token_counts(total)):
        total["cached_input_tokens"] = (previous_cached_tokens or 0) + cached_tokens
    elif input_tokens or output_tokens or total_tokens:
        # A partial cache count would make the run's cache total misleading.
        total["cached_input_tokens"] = None
    total["input_tokens"] += input_tokens
    total["output_tokens"] += output_tokens
    total["total_tokens"] += total_tokens


def usage_int(value: Any) -> int:
    if value is None:
        return 0
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _get_value(value: Any, key: str) -> Any:
    if isinstance(value, dict):
        return value.get(key)
    return getattr(value, key, None)
