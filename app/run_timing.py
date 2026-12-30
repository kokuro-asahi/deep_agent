"""Timing records for a run. The recorded fields contain no model or tool content."""

import asyncio
import json
from collections import Counter
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from threading import Lock
from time import perf_counter

from langchain_core.callbacks import BaseCallbackHandler

from app.model_retry import current_attempt, PROVIDER_ERRORS
from app.credential_redaction import redact_credentials
from app.observability import (
    current_request_id, logger, run_id_var, thread_id_var, user_id_var,
)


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
        self.tools = {}
        self.rows = []
        self.lock = Lock()

    def on_chat_model_start(self, serialized, messages, *, run_id, **kwargs):
        with self.lock:
            info = {"model_call_id": str(run_id)}
            output = {"retry_count": 0, "retry_wait_ms": 0}
            if attempt := current_attempt.get():
                attempt.call_id = str(run_id)
                if attempt.previous_id:
                    info["retry_of"] = attempt.previous_id
                    output.update(retry_count=attempt.retries, retry_wait_ms=attempt.wait_ms)
            self.models[run_id] = (Timing(), info, output)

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
        self._finish(self.models, run_id, "model", "model.call", "completed")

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

    def _append(self, entry, event_type, event_name, status):
        clock, info, output = entry
        identifiers = {"agent": "main"} if self.task_id is None else {"agent": "subagent", "task_id": self.task_id}
        self.rows.append(clock.record(event_type, event_name, status, input_summary={**identifiers, **info},
                                      output_summary=output or None))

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
        await save_timings(rows)
