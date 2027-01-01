import json
import asyncio
from collections.abc import AsyncIterator
from asyncio import to_thread
from contextlib import closing
from typing import Any

from app.agent_execution_guard import ExecutionGuard, current_guard, dsml_offset, is_partial_dsml_prefix
from app.config import Settings
from app.models import ModelConnectionSpec, ThinkingOptions
from app.errors import AppError, ErrorCode
from app.observability import run_id_var
from app.output_guard import SummaryPrefix
from app.run_timing import GraphTimings, timing_status
from app.runtime import extract_text, normalize_todos, runtime
from app.usage import TokenUsage, add_usage, empty_usage, has_reported_usage, usage_from_message


_STREAM_DONE = object()


class AgentClient:
    def __init__(self, settings: Settings):
        self.settings = settings
        self._agent = None
        self.model_id: str | None = None
        self.model_spec: ModelConnectionSpec | None = None
        self.thinking_options: ThinkingOptions | None = None
        self.invoke_usage = empty_usage()

    def _ensure_agent(self, active_skill_ids: list[str]) -> Any:
        if self.settings.agent_backend == "echo":
            return None
        if self.settings.agent_backend != "deepagents":
            raise ValueError(f"Unsupported AGENT_BACKEND: {self.settings.agent_backend}")
        return runtime.get_agent(active_skill_ids, **self.model_options())

    def model_options(self):
        options = {}
        if self.thinking_options is not None:
            options["thinking_options"] = self.thinking_options
        if self.model_spec is not None:
            options["model_spec"] = self.model_spec
        if self.model_id is not None:
            options["model_id"] = self.model_id
        return options

    async def ainvoke(
        self,
        messages: list[dict[str, Any]],
        user_id: str,
        thread_id: str,
        context_version: int,
        active_skill_ids: list[str],
    ) -> dict[str, Any]:
        usage = self.invoke_usage = empty_usage()
        if self.settings.agent_backend == "echo":
            text = _last_user_text(messages)
            return {
                "message": f"Echo: {text}",
                "usage": usage,
            }

        agent = self._ensure_agent(active_skill_ids)
        config = _agent_config(user_id, thread_id, context_version, active_skill_ids,
                               requires_model_context=bool(self.model_options()))
        timings = GraphTimings()
        config["callbacks"] = [*config.get("callbacks", []), timings]
        status = "completed"
        guard = ExecutionGuard(self.settings, run_id_var.get(), active_skill_ids=active_skill_ids,
                               user_text=_last_user_text(messages), timings=timings)
        token = current_guard.set(guard)
        try:
            result = await join_thread(_invoke_agent, agent, messages, config, usage, timings)
            add_usage(usage, guard.document_usage)
            guard.check_delivery()
            if not guard.active:
                _enforce_tool_call_limit(result.get("trace_messages", []), self.settings.max_tool_calls)
            return result
        except BaseException as exc:
            status = timing_status(exc)
            raise
        finally:
            current_guard.reset(token)
            await timings.save(status)

    async def astream_text(
        self,
        messages: list[dict[str, Any]],
        user_id: str,
        thread_id: str,
        context_version: int,
        active_skill_ids: list[str],
    ) -> AsyncIterator[str]:
        async for event in self.astream_events(messages, user_id, thread_id, context_version, active_skill_ids):
            if event["type"] == "text":
                yield event["text"]

    async def astream_events(
        self,
        messages: list[dict[str, Any]],
        user_id: str,
        thread_id: str,
        context_version: int,
        active_skill_ids: list[str],
    ) -> AsyncIterator[dict[str, Any]]:
        if self.settings.agent_backend == "echo":
            response = f"Echo: {_last_user_text(messages)}"
            for chunk in _chunk_text(response):
                yield {"type": "text", "text": chunk}
            return

        agent = self._ensure_agent(active_skill_ids)
        config = _agent_config(user_id, thread_id, context_version, active_skill_ids,
                               requires_model_context=bool(self.model_options()))
        timings = GraphTimings()
        config["callbacks"] = [*config.get("callbacks", []), timings]
        stream = agent.stream({"messages": messages}, config, stream_mode=["messages", "updates"])
        status = "completed"
        guard = ExecutionGuard(self.settings, run_id_var.get(), active_skill_ids=active_skill_ids,
                               user_text=_last_user_text(messages), timings=timings)
        token = current_guard.set(guard)
        try:
            tool_call_chunks: dict[str, dict[str, Any]] = {}
            emitted_tool_calls: set[str] = set()
            # Raw deltas may contain rejected tasks or pre-merge edits. Emit
            # only accepted IDs for tools that the middleware can rewrite.
            deferred = {"task", "batch_task"} if getattr(self.settings, "subagents_enabled", False) else set()
            # A single malformed write discards its entire parallel batch, including searches.
            accepted_only = getattr(self.settings, "sandbox_enabled", False)
            tool_callbacks = 0
            total_usage = empty_usage()
            text_filter = _StreamTextFilter()
            prefix = SummaryPrefix()
            while True:
                event = await join_thread(_next_stream_item, stream)
                if event is _STREAM_DONE:
                    break
                mode, event = event
                if mode == "updates":
                    timings.record_compression(event)
                    # Raw chunks may include rejected attempts. For ambiguous
                    # prefixes and file deliveries publish only accepted updates.
                    if isinstance(model := event.get("model"), dict):
                        buffered = guard.deliveries or prefix.hold or prefix.pending
                        for message in model.get("messages") or []:
                            if accepted_only or deferred or prefix.hold:
                                for record in _tool_call_records(message):
                                    key = _trace_key(record)
                                    if key in emitted_tool_calls or (not accepted_only and not prefix.hold and record["tool_name"] not in deferred):
                                        continue
                                    emitted_tool_calls.add(key)
                                    yield {"type": "trace", "message": {"role": "tool_call", "content": [record]}}
                            if buffered and not getattr(message, "tool_calls", None):
                                if text := _extract_stream_text(message):
                                    guard.check_delivery()
                                    yield {"type": "text", "text": text}
                        prefix = SummaryPrefix()
                        if buffered:
                            text_filter = _StreamTextFilter()
                    for update in event.values():
                        if isinstance(update, dict) and "todos" in update:
                            yield {"type": "plan", "todos": normalize_todos(update["todos"])}
                    continue
                candidate = _candidate_message(event)
                usage = usage_from_message(candidate)
                if has_reported_usage(usage):
                    add_usage(total_usage, usage)
                    yield {"type": "usage", "usage": usage}
                text = prefix.feed(text_filter.feed(candidate))
                if prefix.hold:
                    continue
                if text and not guard.deliveries:
                    yield {"type": "text", "text": text}
                for record in _extract_stream_tool_calls(candidate, tool_call_chunks):
                    key = _trace_key(record)
                    if accepted_only or guard.reason or record["tool_name"] in deferred or key in emitted_tool_calls:
                        continue
                    emitted_tool_calls.add(key)
                    yield {"type": "trace", "message": {"role": "tool_call", "content": [record]}}
                callback = _tool_callback_record(candidate)
                if callback:
                    if not guard.active:
                        tool_callbacks += 1
                        _raise_if_tool_call_limit_exceeded(tool_callbacks, self.settings.max_tool_calls)
                    tool_call_id = callback.get("tool_call_id")
                    if tool_call_id:
                        record = _tool_call_record_from_chunks(tool_call_chunks, tool_call_id)
                        key = _trace_key(record) if record else ""
                        if not accepted_only and record and record["tool_name"] not in deferred and key not in emitted_tool_calls:
                            emitted_tool_calls.add(key)
                            yield {"type": "trace", "message": {"role": "tool_call", "content": [record]}}
                    yield {"type": "trace", "message": {"role": "tool_callback", "content": [callback]}}

            guard.check_delivery()
            if not guard.deliveries and not prefix.hold and (prefix.pending or text_filter.pending):
                yield {"type": "text", "text": prefix.pending + text_filter.pending}
            for record in _flush_tool_call_chunks(tool_call_chunks):
                key = _trace_key(record)
                if accepted_only or guard.reason or record["tool_name"] in deferred or key in emitted_tool_calls:
                    continue
                emitted_tool_calls.add(key)
                yield {"type": "trace", "message": {"role": "tool_call", "content": [record]}}
            if has_reported_usage(guard.document_usage):
                add_usage(total_usage, guard.document_usage)
                yield {"type": "usage", "usage": guard.document_usage}
            if has_reported_usage(total_usage):
                yield {"type": "usage_total", "usage": total_usage}
        except BaseException as exc:
            status = timing_status(exc)
            raise
        finally:
            try:
                await join_thread(stream.close)
            finally:
                current_guard.reset(token)
                await timings.save(status)


def _agent_config(user_id, thread_id, context_version, active_skill_ids, *, requires_model_context=False):
    from uuid import uuid4

    config = runtime.config(user_id, thread_id, context_version)
    tool_limit = getattr(runtime.settings, "max_tool_calls", 10)
    config["recursion_limit"] = max(50, tool_limit * 8 + 16) if tool_limit > 0 else 1000
    config["configurable"]["subagent_scope"] = {
        "requires_model_context": requires_model_context,
        "user_id": user_id, "thread_id": thread_id, "context_version": context_version,
        "run_id": run_id_var.get() or f"invoke_{uuid4().hex}", "active_skill_ids": list(active_skill_ids),
    }
    if getattr(runtime.settings, "sandbox_enabled", False):
        config["configurable"]["sandbox_scope"] = {
            "user_id": user_id, "thread_id": thread_id,
            "run_id": config["configurable"]["subagent_scope"]["run_id"],
        }
    return config


async def join_thread(operation, *args, **kwargs):
    """Cancellation must not release a Session lock while sync work continues."""
    task = asyncio.create_task(to_thread(operation, *args, **kwargs))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        # The SDK process timeout still bounds shell execution. Await the sync
        # call before callers close streams or release the Run lock.
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                continue
        # Retrieve any exception so a cancelled caller does not leak it.
        if not task.cancelled():
            task.exception()
        raise


def _last_user_text(messages: list[dict[str, Any]]) -> str:
    for message in reversed(messages):
        if message.get("role") != "user":
            continue
        content = message.get("content", "")
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            texts = [block.get("text", "") for block in content if block.get("type") == "text"]
            return " ".join(texts).strip()
    return ""


def _chunk_text(text: str, size: int = 24) -> list[str]:
    return [text[index : index + size] for index in range(0, len(text), size)] or [""]


def _invoke_agent(agent, messages, config, usage: TokenUsage, timings: GraphTimings):
    result = None
    # Values include checkpoint history. Model updates only include calls from this run.
    with closing(agent.stream({"messages": messages}, config, stream_mode=["updates", "values"])) as stream:
        for mode, payload in stream:
            if mode == "values":
                result = payload
            else:
                timings.record_compression(payload)
            if mode == "updates" and isinstance(update := payload.get("model"), dict):
                for message in update.get("messages") or []:
                    add_usage(usage, usage_from_message(message))
    return _normalize_agent_result(result, usage)


def _normalize_agent_result(result: Any, usage: TokenUsage) -> dict[str, Any]:
    messages = result.get("messages", []) if isinstance(result, dict) else []
    if messages:
        last = messages[-1]
        return {
            "message": extract_text(last),
            "usage": usage,
            "trace_messages": _extract_trace_messages(messages),
            "todos": normalize_todos(result.get("todos")),
        }
    return {
        "message": "",
        "usage": usage,
        "trace_messages": [],
        "todos": normalize_todos(result.get("todos")) if isinstance(result, dict) else [],
    }


class _StreamTextFilter:
    """Hold a partial marker across chunks, then suppress markup until the next model response."""

    def __init__(self):
        self.pending = ""
        self.suppressed = False
        self.message_id = None

    def feed(self, candidate):
        text = _extract_stream_text(candidate)
        message_id = getattr(candidate, "id", None)
        if self.suppressed:
            if message_id == self.message_id:
                if getattr(candidate, "chunk_position", None) == "last":
                    self.suppressed = False
                return ""
            self.suppressed = False
        if not text:
            return ""
        text = self.pending + text
        self.pending = ""
        offset = dsml_offset(text)
        if offset >= 0:
            self.message_id = message_id
            self.suppressed = getattr(candidate, "chunk_position", None) != "last"
            return text[:offset]
        start = text.rfind("<")
        if start >= 0 and is_partial_dsml_prefix(text[start:]):
            self.pending = text[start:]
            return text[:start]
        return text


def _extract_stream_text(event: Any) -> str:
    candidate = _candidate_message(event)
    if _should_suppress_stream_text(_event_metadata(event)):
        return ""
    message_type = getattr(candidate, "type", None)
    class_name = candidate.__class__.__name__
    if message_type not in {"ai", "AIMessageChunk"} and class_name not in {"AIMessage", "AIMessageChunk"}:
        return ""
    content = getattr(candidate, "content", None)
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        # Providers may include reasoning/thinking blocks in a multimodal response.
        # Only explicit final-output text blocks belong in the client-facing stream.
        return "".join(
            block["text"]
            for block in content
            if isinstance(block, dict)
            and block.get("type") in {"text", "output_text"}
            and isinstance(block.get("text"), str)
        )
    return ""


def _candidate_message(event: Any) -> Any:
    if isinstance(event, tuple) and event:
        return event[0]
    return event


def _event_metadata(event: Any) -> dict[str, Any]:
    if isinstance(event, tuple) and len(event) > 1 and isinstance(event[1], dict):
        return event[1]
    return {}


def _should_suppress_stream_text(metadata: dict[str, Any]) -> bool:
    """Keep tool-node output and tool summaries out of the assistant response."""
    nested_metadata = metadata.get("metadata") if isinstance(metadata.get("metadata"), dict) else {}
    tags = _metadata_tags(metadata.get("tags")) + _metadata_tags(metadata.get("ls_tags"))
    nested_tags = _metadata_tags(nested_metadata.get("tags"))
    if metadata.get("suppress_stream_text") or nested_metadata.get("suppress_stream_text"):
        return True
    if "tool_result_summary" in {*tags, *nested_tags}:
        return True
    return metadata.get("langgraph_node") == "tools"


def _metadata_tags(value: Any) -> list[str]:
    if isinstance(value, list):
        return [item for item in value if isinstance(item, str)]
    if isinstance(value, str):
        return [value]
    return []


def _extract_trace_messages(messages: list[Any]) -> list[dict[str, Any]]:
    trace_messages: list[dict[str, Any]] = []
    for message in messages:
        for record in _tool_call_records(message):
            trace_messages.append({"role": "tool_call", "content": [record]})
        callback = _tool_callback_record(message)
        if callback:
            trace_messages.append({"role": "tool_callback", "content": [callback]})
    return trace_messages


def _enforce_tool_call_limit(trace_messages: list[dict[str, Any]], limit: int) -> None:
    callbacks = sum(1 for message in trace_messages if message.get("role") == "tool_callback")
    _raise_if_tool_call_limit_exceeded(callbacks, limit)


def _raise_if_tool_call_limit_exceeded(count: int, limit: int) -> None:
    if limit <= 0 or count <= limit:
        return
    raise AppError(
        ErrorCode.TOOL_CALL_FAILED,
        f"工具调用次数超过限制（最多 {limit} 次）",
        retryable=False,
    )


def _tool_call_records(message: Any) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    tool_calls = getattr(message, "tool_calls", None) or []
    for tool_call in tool_calls:
        name = _get_value(tool_call, "name")
        args = _get_value(tool_call, "args")
        tool_call_id = _get_value(tool_call, "id") or _get_value(tool_call, "tool_call_id")
        if not name:
            continue
        records.append(
            {
                "type": "tool_call",
                "tool_call_id": tool_call_id,
                "tool_name": name,
                "arguments": _jsonable(args),
            }
        )
    if records:
        return records

    raw_tool_calls = getattr(message, "additional_kwargs", {}).get("tool_calls", [])
    for tool_call in raw_tool_calls:
        function = tool_call.get("function", {})
        name = function.get("name")
        if not name:
            continue
        records.append(
            {
                "type": "tool_call",
                "tool_call_id": tool_call.get("id"),
                "tool_name": name,
                "arguments": _parse_json_object(function.get("arguments")),
            }
        )
    return records


def _extract_stream_tool_calls(
    message: Any,
    tool_call_chunks: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    records = _tool_call_records(message)

    chunks = getattr(message, "tool_call_chunks", None) or []
    message_id = getattr(message, "id", None)
    updated = []
    for index, chunk in enumerate(chunks):
        chunk_id = _get_value(chunk, "id")
        chunk_index = _get_value(chunk, "index")
        stream_index = chunk_index if chunk_index is not None else index
        # Only the first OpenAI-compatible delta normally contains the call ID.
        # Associate subsequent argument deltas by message and index, including 0.
        previous_key = next((key for key, value in reversed(tool_call_chunks.items())
                             if value.get("stream_message_id") == message_id
                             and value.get("stream_index") == stream_index
                             and (not chunk_id or not value.get("tool_call_id"))), None)
        key = str(chunk_id) if chunk_id else previous_key or f"{message_id}:{stream_index}"
        if chunk_id and previous_key and previous_key != key:
            tool_call_chunks[key] = tool_call_chunks.pop(previous_key)
        current = tool_call_chunks.setdefault(key, {"tool_call_id": chunk_id, "tool_name": "", "arguments": ""})
        current.update(stream_message_id=message_id, stream_index=stream_index)
        if chunk_id:
            current["tool_call_id"] = chunk_id
        name = _get_value(chunk, "name")
        if name:
            current["tool_name"] = name
        args = _get_value(chunk, "args")
        if isinstance(args, str):
            current["arguments"] += args
        elif isinstance(args, dict):
            current["arguments"] = json.dumps(args, ensure_ascii=False)
        updated.append(current)

    if chunks:
        # LangChain's per-delta tool_calls may contain empty or partial arguments.
        # Emit the accumulated record only when its JSON object is complete.
        return [record for chunk in updated
                if _stream_tool_call_arguments_ready(record := _tool_call_record_from_chunk(chunk))]
    if records:
        return [record for record in records if _stream_tool_call_arguments_ready(record)]
    return []


def _tool_call_record_from_chunks(tool_call_chunks: dict[str, dict[str, Any]], tool_call_id: str) -> dict[str, Any] | None:
    for chunk in tool_call_chunks.values():
        if chunk.get("tool_call_id") != tool_call_id:
            continue
        if not chunk.get("tool_name"):
            return None
        record = _tool_call_record_from_chunk(chunk)
        if not _stream_tool_call_arguments_ready(record):
            return None
        return record
    return None


def _flush_tool_call_chunks(tool_call_chunks: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    records = []
    for chunk in tool_call_chunks.values():
        if chunk.get("tool_name"):
            record = _tool_call_record_from_chunk(chunk)
            if _stream_tool_call_arguments_ready(record):
                records.append(record)
    return records


def _tool_call_record_from_chunk(chunk: dict[str, Any]) -> dict[str, Any]:
    raw_arguments = chunk.get("arguments") or ""
    return {
        "type": "tool_call",
        "tool_call_id": chunk.get("tool_call_id"),
        "tool_name": chunk.get("tool_name"),
        "arguments": _parse_json_object(raw_arguments),
    }


def _stream_tool_call_arguments_ready(record: dict[str, Any]) -> bool:
    if not record.get("tool_name"):
        return False
    arguments = record.get("arguments")
    if record.get("tool_name") == "bocha_search":
        return isinstance(arguments, dict) and bool(arguments)
    return isinstance(arguments, dict)


def _tool_callback_record(message: Any) -> dict[str, Any] | None:
    message_type = getattr(message, "type", None)
    class_name = message.__class__.__name__
    if message_type != "tool" and class_name != "ToolMessage":
        return None
    content = getattr(message, "content", "")
    if getattr(message, "name", None) == "publish_sandbox_files" and isinstance(getattr(message, "artifact", None), dict):
        content = message.artifact
    status = getattr(message, "status", None) or "completed"
    return {
        "type": "tool_callback",
        "tool_call_id": getattr(message, "tool_call_id", None),
        "tool_name": getattr(message, "name", None),
        "status": status,
        "result": _result_payload(content),
        "error": _result_payload(content) if status == "error" else None,
    }


def _result_payload(content: Any) -> dict[str, Any]:
    if isinstance(content, str):
        parsed = _parse_json_object(content)
        if parsed != content:
            return {"type": "json", "content": parsed}
        return {"type": "text", "content": content}
    return {"type": "json", "content": _jsonable(content)}


def _parse_json_object(value: Any) -> Any:
    if not isinstance(value, str):
        return _jsonable(value)
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return value


def _jsonable(value: Any) -> Any:
    if value is None or isinstance(value, str | int | float | bool):
        return value
    if isinstance(value, list | tuple):
        return [_jsonable(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    return str(value)


def _get_value(value: Any, key: str) -> Any:
    if isinstance(value, dict):
        return value.get(key)
    return getattr(value, key, None)


def _trace_key(record: dict[str, Any]) -> str:
    return json.dumps(record, ensure_ascii=False, sort_keys=True, default=str)


def _next_stream_item(stream: Any) -> Any:
    from app.run_cancellation import check_cancelled
    check_cancelled()
    try:
        return next(stream)
    except StopIteration:
        return _STREAM_DONE
