"""Per-invocation child telemetry. Never retain model content or tool arguments."""

import asyncio
import logging
from time import time_ns

from langchain_core.callbacks import AsyncCallbackHandler

from app.model_retry import current_attempt
from app.usage import usage_from_message


logger = logging.getLogger(__name__)


def now_ms():
    return time_ns() // 1_000_000


class SubagentMonitor(AsyncCallbackHandler):
    # Update counters on the graph's event loop. SQL runs separately at most once a second.
    run_inline = True

    def __init__(self, tool_limit):
        self.state = dict(started_at_ms=now_ms(), phase="preparing", model_calls=0,
                          tool_calls=0, tool_limit=tool_limit, retries=0)
        self.pending_tools = {}
        self.model_run = None

    async def on_chat_model_start(self, serialized, messages, *, run_id, **kwargs):
        self.model_run = run_id
        attempt = current_attempt.get()
        if attempt:
            attempt.on_monitor_start = self._request_started
        if attempt and attempt.previous_id:
            self.state["retries"] += 1
        self.state.update(phase="waiting", model_calls=self.state["model_calls"] + 1,
                          model_started_at_ms=now_ms(), model_ended_at_ms=None,
                          first_chunk_at_ms=None, last_chunk_at_ms=None, chunks=0)

    def _request_started(self):
        self.state["model_started_at_ms"] = now_ms()

    async def on_llm_new_token(self, token, *, run_id, chunk=None, **kwargs):
        if run_id != self.model_run:
            return
        # Tool arguments can stream with empty text. Ignore metadata-only frames.
        message = getattr(chunk, "message", None)
        if not (token or getattr(message, "tool_call_chunks", None) or getattr(message, "additional_kwargs", None)):
            return
        now = now_ms()
        self.state.update(phase="streaming", first_chunk_at_ms=self.state["first_chunk_at_ms"] or now,
                          last_chunk_at_ms=now, chunks=self.state["chunks"] + 1)

    async def on_retry(self, retry_state, *, run_id, **kwargs):
        if run_id == self.model_run:
            self.state["retries"] += 1

    async def on_llm_end(self, response, *, run_id, **kwargs):
        if run_id != self.model_run:
            return
        self.model_run = None
        now = now_ms()
        self.state.update(phase="processing", model_ended_at_ms=now)
        duration = now - self.state["model_started_at_ms"]
        tokens = sum(usage_from_message(getattr(g, "message", None))["output_tokens"]
                     for group in response.generations for g in group)
        self.state["last_tokens_per_second"] = round(tokens * 1000 / duration, 1) if tokens and duration > 0 else None

    def tool_started(self, call):
        if not self.pending_tools:
            self.state["tools_started_at_ms"] = now_ms()
        self.pending_tools[call["id"]] = call["name"]
        self.state["phase"] = "tools"

    def tool_returned(self, call_id, executed):
        self.pending_tools.pop(call_id, None)
        self.state["tool_calls"] = executed
        if not self.pending_tools:
            self.state["phase"] = "processing"

    def snapshot(self):
        return {**self.state, "tools": list(self.pending_tools.values())}

    async def publish(self, store, task_id, worker_id):
        last = None
        while True:
            current = self.snapshot()
            if current != last:
                try:
                    await asyncio.to_thread(store.save_monitor, task_id, worker_id, current)
                    last = current
                except Exception:
                    logger.warning("Could not save subagent monitoring data for %s", task_id, exc_info=True)
            await asyncio.sleep(1)
