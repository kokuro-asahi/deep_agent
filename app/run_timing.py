"""Timing records for a run. The recorded fields contain no model or tool content."""

import asyncio
import json
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from threading import Lock
from time import perf_counter

from langchain_core.callbacks import BaseCallbackHandler

from app.active_context import context_stats
from app.usage import usage_from_messages, normalize_usage
from app.sandbox.edit_validation import edit_summary
from app.model_retry import current_attempt, PROVIDER_ERRORS
from app.credential_redaction import redact_credentials
from app.observability import (
    current_request_id, logger, run_id_var, thread_id_var, user_id_var,
)

# Sync and async HTTP hooks must both return without waiting for a DB connection.
_model_writes = ThreadPoolExecutor(max_workers=4, thread_name_prefix="model-timing")


def _start_model_event(context, started_at, details):
    from app.business_store import business_store

    try:
        return business_store.start_model_call(*context, started_at, details)
    except Exception:
        logger.warning("Could not start model timing for %s", context[1], exc_info=True)
        return None


def _finish_model_event(start, context, row):
    from app.business_store import business_store

    try:
        event_id = start.result()
        if event_id is None:
            business_store.record_run_timings(*context, [row])
        else:
            business_store.finish_model_call(event_id, *row[2:])
    except Exception:
        logger.warning("Could not finish model timing for %s", context[1], exc_info=True)


class Timing:
    def __init__(self):
        self.started_at = datetime.now(timezone.utc)
        self.started = perf_counter()

    def elapsed_ms(self):
        return round((perf_counter() - self.started) * 1000)

    def record(self, event_type, event_name, status, *, input_summary=None, output_summary=None):
        return (
            event_type, event_name, status, self.elapsed_ms(),
            {**(input_summary or {}), "started_at": self.started_at.isoformat(),
             "ended_at": datetime.now(timezone.utc).isoformat()},
            output_summary,
        )


def timing_status(error):
    if isinstance(error, (asyncio.CancelledError, GeneratorExit)):
        return "cancelled"
    if isinstance(error, TimeoutError):
        return "timeout"
    return "failed"


async def save_timings(rows):
    run_id = run_id_var.get()
    if not run_id or not rows:
        return
    from app.business_store import business_store

    try:
        await asyncio.to_thread(
            business_store.record_run_timings, current_request_id(), run_id,
            user_id_var.get(), thread_id_var.get(), rows,
        )
    except Exception:
        logger.warning("Could not record timing data for %s", run_id)


@asynccontextmanager
async def timed_step(event_type, event_name):
    clock = Timing()
    status = "completed"
    try:
        yield
    except BaseException as exc:
        status = timing_status(exc)
        raise
    finally:
        await save_timings([clock.record(event_type, event_name, status)])


class PlanTimings:
    def __init__(self):
        self.active = {}
        self.next_id = 0
        self.rows = []

    def update(self, todos):
        occurrences = Counter()
        remaining = {}
        for index, todo in enumerate(todos, 1):
            content = todo["content"]
            occurrences[content] += 1
            key = (content, occurrences[content])
            previous = self.active.pop(key, None)
            if todo["status"] == "in_progress":
                if previous is None:
                    self.next_id += 1
                    previous = Timing(), {"step_id": self.next_id, "position": index}
                remaining[key] = previous
            elif previous:
                self._finish(previous, "completed" if todo["status"] == "completed" else "replanned")
        for previous in self.active.values():
            self._finish(previous, "replanned")
        self.active = remaining

    def finish(self, status):
        for entry in self.active.values():
            self._finish(entry, "interrupted" if status == "completed" else status)
        return self.rows

    def _finish(self, entry, status):
        clock, info = entry
        self.rows.append(clock.record("plan", "plan.step", status, input_summary=info))


class GraphTimings(BaseCallbackHandler):
    run_inline = True

    def __init__(self, task_id=None):
        self.task_id = task_id
        self.models = {}
        self.model_starts = {}
        self.model_finishes = []
        self.tools = {}
        self.rows = []
        self.lock = Lock()

    def record_repetition(self, info):
        with self.lock:
            self._append((Timing(), info, {}), "diagnostic", "tool.repetition", "warning")

    def record_compression(self, updates):
        for update in updates.values():
            event = update.get("_summarization_event") if isinstance(update, dict) else None
            if not isinstance(event, dict):
                continue
            size, cutoff = event.get("created_at_index"), event.get("cutoff_index")
            output = {"archived": bool(event.get("file_path"))}
            if isinstance(size, int) and isinstance(cutoff, int):
                output.update(history_messages=size, retained_messages=max(0, size - cutoff))
            with self.lock:
                self._append((Timing(), {}, output), "context", "context.compressed", "completed")

    def on_chat_model_start(self, serialized, messages, *, run_id, **kwargs):
        stats = context_stats(messages)
        with self.lock:
            info = {"model_call_id": str(run_id), "context": stats}
            if (kwargs.get("metadata") or {}).get("lc_source") == "summarization":
                info["summarization"] = True
            output = {"retry_count": 0, "retry_wait_ms": 0}
            if attempt := current_attempt.get():
                attempt.call_id = str(run_id)
                attempt.on_dispatch = lambda: self._model_dispatched(run_id)
                if attempt.previous_id:
                    info["retry_of"] = attempt.previous_id
                    output.update(retry_count=attempt.retries, retry_wait_ms=attempt.wait_ms)
            self.models[run_id] = (Timing(), info, output)

    def _model_dispatched(self, run_id):
        with self.lock:
            if run_id not in self.models or str(run_id) in self.model_starts:
                return
            original, info, output = self.models[run_id]
            output["before_http_ms"] = original.elapsed_ms()
            clock = Timing()
            info["timing_source"] = "http_request"
            self.models[run_id] = (clock, info, output)
            if run_id_var.get():
                context = (current_request_id(), run_id_var.get(), user_id_var.get(), thread_id_var.get())
                details = {**self._identifiers(), **info, "started_at": clock.started_at.isoformat()}
                start = _model_writes.submit(_start_model_event, context, clock.started_at, details)
                self.model_starts[str(run_id)] = (start, context)

            def mark(field):
                with self.lock:
                    output.setdefault(field, clock.elapsed_ms())

            return mark

    def on_llm_new_token(self, token, *, run_id, chunk=None, **kwargs):
        message = getattr(chunk, "message", None)
        extra = getattr(message, "additional_kwargs", {})
        if not (token or getattr(message, "tool_call_chunks", None)
                or extra.get("reasoning_content") or extra.get("reasoning") or extra.get("function_call")):
            return
        if attempt := current_attempt.get():
            attempt.mark_output()
        with self.lock:
            if entry := self.models.get(run_id):
                clock, _, output = entry
                if "first_chunk_ms" not in output:
                    output["first_chunk_ms"] = clock.elapsed_ms()

    def on_retry(self, retry_state, *, run_id, **kwargs):
        with self.lock:
            if entry := self.models.get(run_id):
                output = entry[2]
                output["retry_count"] += 1
                output["retry_wait_ms"] += round(getattr(retry_state.next_action, "sleep", 0) * 1000)

    def on_llm_end(self, response, *, run_id, **kwargs):
        # Keep identifiers for joining trace events, never prompt or response bodies.
        generations = getattr(response, "generations", None) or []
        if generations and generations[0]:
            message = getattr(generations[0][0], "message", None)
            calls = getattr(message, "tool_calls", None)
            if isinstance(calls, list):
                with self.lock:
                    if entry := self.models.get(run_id):
                        entry[2]["tool_call_ids"] = [
                            call["id"] for call in calls
                            if isinstance(call, dict) and isinstance(call.get("id"), str) and call["id"]
                        ]
        usage = usage_from_messages([getattr(g, "message", None)
                                     for batch in generations for g in batch[:1]])
        if not usage["total_tokens"]:
            raw = getattr(response, "llm_output", None) or {}
            usage = normalize_usage(raw.get("token_usage") or raw.get("usage"))
        with self.lock:
            if entry := self.models.pop(run_id, None):
                if usage["total_tokens"]:
                    entry[2].update(usage)
                self._append(entry, "model", "model.call", "completed")

    def on_llm_error(self, error, *, run_id, **kwargs):
        with self.lock:
            if entry := self.models.pop(run_id, None):
                if isinstance(error, PROVIDER_ERRORS):
                    entry[2].update(exception_type=type(error).__name__,
                                    upstream_error=redact_credentials(str(error))[:1500],
                                    http_status=getattr(error, "status_code", None))
                self._append(entry, "model", "model.call", timing_status(error))

    def on_tool_start(self, serialized, input_str, *, run_id, tool_call_id=None, **kwargs):
        name = (serialized or {}).get("name") or kwargs.get("name") or "unknown"
        with self.lock:
            self.tools[run_id] = (Timing(), {
                "tool_run_id": str(run_id), "tool_call_id": tool_call_id, "tool_name": name,
                **edit_summary(name, kwargs.get("inputs")),
            }, {})

    def on_tool_end(self, output, *, run_id, **kwargs):
        with self.lock:
            entry = self.tools.pop(run_id, None)
            if entry is None:
                return
            status = "failed" if getattr(output, "status", None) == "error" else "completed"
            if entry[1]["tool_name"] in {"submit_image_video", "submit_audio_video", "get_video_status", "download_video"}:
                result = getattr(output, "content", None)
                if isinstance(result, str):
                    try:
                        result = json.loads(result)
                    except ValueError:
                        result = None
                if isinstance(result, dict):
                    video_id = result.get("task_id") or result.get("request_id")
                    if isinstance(video_id, str) and video_id.startswith("wan_"):
                        entry[2]["video_task_id"] = video_id
                    outcome = result.get("status")
                    if outcome in ("submitting", "queued", "processing", "completed", "succeeded", "capacity_full", "unknown", "failed"):
                        entry[2]["video_status"] = outcome
                    if outcome == "failed" or result.get("query_error"):
                        status = "failed"
            self._append(entry, "tool", "tool.execution", status)

    def on_tool_error(self, error, *, run_id, **kwargs):
        self._finish(self.tools, run_id, "tool", "tool.execution", timing_status(error))

    def _finish(self, pending, run_id, event_type, event_name, status):
        with self.lock:
            if entry := pending.pop(run_id, None):
                self._append(entry, event_type, event_name, status)

    def _identifiers(self):
        return {"agent": "main"} if self.task_id is None else {"agent": "subagent", "task_id": self.task_id}

    def _append(self, entry, event_type, event_name, status):
        clock, info, output = entry
        row = clock.record(event_type, event_name, status, input_summary={**self._identifiers(), **info},
                           output_summary=output or None)
        if event_type == "model" and (pending := self.model_starts.pop(info["model_call_id"], None)):
            self.model_finishes.append(_model_writes.submit(_finish_model_event, *pending, row))
        else:
            self.rows.append(row)

    async def save(self, status):
        with self.lock:
            # Callback handlers may not receive an end event when a graph is closed.
            for pending, event_type, name in (
                (self.models, "model", "model.call"), (self.tools, "tool", "tool.execution"),
            ):
                for entry in pending.values():
                    self._append(entry, event_type, name, "interrupted" if status == "completed" else status)
                pending.clear()
            rows, self.rows = self.rows, []
            finishes, self.model_finishes = self.model_finishes, []
        if finishes:
            await asyncio.gather(*(asyncio.wrap_future(job) for job in finishes))
        await save_timings(rows)
