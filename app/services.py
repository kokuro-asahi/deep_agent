from collections.abc import AsyncIterator
from contextlib import aclosing
from asyncio import to_thread
import asyncio
import re
from time import perf_counter
from typing import Any

from fastapi import HTTPException

from app.agent import AgentClient
from app.attachments import import_attachments, needs_import, stored_content
from app.business_store import business_store
from app.config import get_settings
from app.document_parsing import is_document, parse_document_attachments, parsing_enabled
from app.errors import classify_run_error, preflight_image_downloads, raise_thread_not_found
from app.model_messages import model_messages
from app.model_guard import ModelDisclosureGuard
from app.models import request_model_spec, request_thinking_options
from app.observability import current_request_id, duration_ms, log_agent_event, run_context
from app.run_timing import PlanTimings, Timing, save_timings, timed_step, timing_status
from app.runtime import runtime
from app.sandbox.skill_packages import preflight_skills
from app.schemas import (
    RunRequest,
    RunResponse,
    ThreadMessagesResponse,
    UserListResponse,
    UserThreadsResponse,
    Usage,
)
from app.file_links import DeliveryText, delivered_message, downloads, repair_links
from app.tool_sse import artifacts_from_tool_trace, tool_trace_sse_event
from app.usage import add_usage, empty_usage
import logging


logger = logging.getLogger(__name__)
_INLINE_BASE64_DATA_URL = re.compile(
    r"data:[\w.+/-]*(?:;[\w.+-]+=[^,;\s\"'<>()]*)*;base64,[\w+/%=-]*",
    re.IGNORECASE | re.ASCII,
)


class RunService:
    def __init__(self):
        settings = get_settings()
        self.agent = AgentClient(settings)
        self.model_guard = ModelDisclosureGuard(settings)
        self._run_guard = None
        self._stream_initial = None
        self._stream_usage = None

    async def prepare_run(self, request: RunRequest):
        """Reserve the Session before an SSE response sends its headers."""
        self.agent.model_spec = request_model_spec(request)
        self.agent.model_id = request.model if self.agent.model_spec is None else None
        self.model_guard.model_spec = self.agent.model_spec
        self.model_guard.model_id = self.agent.model_id
        self.agent.thinking_options = request_thinking_options(request)
        self.model_guard.thinking_options = self.agent.thinking_options
        if self._run_guard is not None:
            return self._run_guard
        from app.run_guard import RunGuard
        from app.agent import join_thread

        async def check_selection(ids):
            try:
                return await to_thread(preflight_skills, get_settings(), ids)
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc

        # Reject invalid selections before persisting a new conversation.
        plan = None if request.thread_id else await check_selection(request.active_skill_ids)
        thread = await to_thread(business_store.get_or_create_thread, request.user_id,
                                 request.thread_id, request.agent_role, request.agent_prompt,
                                 request.active_skill_ids)
        if not thread:
            raise_thread_not_found()
        if plan is None:
            plan = await check_selection(thread.get("active_skill_ids") or [])
        guard = RunGuard(business_store, request.user_id, thread["thread_id"])
        guard.skill_upload = plan
        # Keep request credentials in the live run only, never the task queue or graph state.
        guard.model_options = self.agent.model_options()
        try:
            await join_thread(guard.open)
            guard.thread = thread
            manager = runtime.get_sandbox_manager()
            if manager:
                await join_thread(manager.recover_interrupted, guard)
            await guard.start_heartbeat(manager)
            self._run_guard = guard
            return guard
        except BaseException:
            await to_thread(guard.close, False)
            raise

    async def finish_run(self):
        if self._run_guard is not None and not getattr(self._run_guard, "closed", False):
            from app.subagents import subagent_worker
            try:
                if self._stream_initial is not None:
                    from app.run_events import run_event_store
                    row = await to_thread(run_event_store.get_run, self._run_guard.user_id, self._run_guard.run_id)
                    if row and row["status"] == "cancelling":
                        self._cancel_requested = True
                if getattr(self, "_cancel_requested", False):
                    await subagent_worker.cancel_parent(self._run_guard.run_id)
                else:
                    await subagent_worker.finish_parent(self._run_guard.run_id)
            finally:
                await self._run_guard.finish(runtime.get_sandbox_manager())

    async def sync_sandbox(self):
        guard = self._run_guard
        if guard is not None:
            await to_thread(guard.check)
            manager = runtime.get_sandbox_manager()
            if manager and guard.used_sandbox:
                from app.agent import join_thread
                async with timed_step("stage", "sandbox.sync"):
                    await join_thread(manager.finish_run, guard)

    async def prepare_attachments(self, content, request, thread_id, sequence, active_skill_ids):
        settings = get_settings()
        if not any(needs_import(block, settings) for block in content):
            return content
        from app.agent import join_thread

        async with timed_step("stage", "attachments.import"):
            content = await join_thread(import_attachments, settings, runtime.get_sandbox_manager(),
                                        self._run_guard.scope, content, ())
        # Replace the initial source descriptors with durable, owned workspace links.
        await _db_event("save_user_message", business_store.save_message,
                        self._run_guard.run_id, request.user_id, thread_id, sequence,
                        "user", stored_content(content), 0, input_summary=_content_summary(content))
        return content

    async def validate_thread_exists(self, request: RunRequest) -> None:
        if not request.thread_id:
            return
        thread = await to_thread(business_store.get_thread, request.user_id, request.thread_id)
        if not thread:
            raise_thread_not_found()

    async def prepare_documents(self, content, request, thread_id, sequence, active_skill_ids):
        settings = get_settings()
        if not parsing_enabled(settings) or not any(is_document(block) for block in content):
            return content
        from app.agent import join_thread

        async def save(value):
            await _db_event("save_user_message", business_store.save_message,
                            self._run_guard.run_id, request.user_id, thread_id, sequence,
                            "user", stored_content(value), 0, input_summary=_content_summary(value))

        await save(_document_status(content, "processing"))
        try:
            async with timed_step("stage", "attachments.parse"):
                content = await join_thread(parse_document_attachments, settings, runtime.get_sandbox_manager(),
                                            self._run_guard.scope, content, ())
        except Exception as exc:
            from app.errors import AppError
            message = exc.message if isinstance(exc, AppError) else "文档解析失败，请重试"
            await save(_document_status(content, "failed", message))
            raise
        await save(content)
        return content

    async def users(self, limit: int) -> UserListResponse:
        users = await to_thread(business_store.list_users, limit)
        return UserListResponse(users=users)

    async def threads(self, user_id: str, limit: int) -> UserThreadsResponse:
        threads = await to_thread(business_store.list_threads, user_id, limit)
        return UserThreadsResponse(user_id=user_id, threads=threads)

    async def run_json(self, request: RunRequest) -> RunResponse:
        await self.prepare_run(request)
        from app.run_cancellation import cancellation_scope
        from app.run_events import run_event_store

        with cancellation_scope() as signal:
            clock = Timing()
            status = "failed"
            execution = asyncio.create_task(self._run_json(request))

            async def watch_cancel():
                while not execution.done():
                    if getattr(self, "_json_initialized", False):
                        try:
                            row = await to_thread(run_event_store.get_run, request.user_id, self._run_guard.run_id)
                        except Exception:
                            logger.warning("Could not check JSON run cancellation: %s", self._run_guard.run_id)
                            await asyncio.sleep(0.5)
                            continue
                        if row and row["status"] == "cancelling":
                            self._cancel_requested = True
                            signal.set()
                            execution.cancel()
                            return
                    await asyncio.sleep(0.5)

            watcher = asyncio.create_task(watch_cancel())
            try:
                response = await execution
                status = response.status
                return response
            except asyncio.CancelledError:
                status = "cancelled"
                signal.set()
                row = (await to_thread(run_event_store.get_run, request.user_id, self._run_guard.run_id)
                       if getattr(self, "_json_initialized", False) else None)
                if not row or row["status"] != "cancelling":
                    raise
                self._cancel_requested = True
                await self.finish_run()
                row = await to_thread(run_event_store.finish_cancel, request.user_id, self._run_guard.run_id)
                return RunResponse(**{**row, "message": row.get("message") or "", "usage": row.get("usage") or {}})
            finally:
                watcher.cancel()
                await asyncio.gather(watcher, return_exceptions=True)
                try:
                    await self.finish_run()
                finally:
                    with run_context(run_id=self._run_guard.run_id, user_id=request.user_id,
                                     thread_id=self._run_guard.thread["thread_id"]):
                        await save_timings([clock.record("run", "run.execution", status, input_summary={"mode": "json"})])

    async def _run_json(self, request: RunRequest) -> RunResponse:
        thread = self._run_guard.thread
        thread_id = thread["thread_id"]
        context_version = int(thread["context_version"])
        agent_role = thread.get("agent_role")
        agent_prompt = thread.get("agent_prompt")
        active_skill_ids = list(thread.get("active_skill_ids") or [])
        run_id = self._run_guard.run_id
        content = _content(request)
        await _attach_request_context(run_id, request.user_id, thread_id)
        with run_context(
            run_id=run_id,
            user_id=request.user_id,
            thread_id=thread_id,
        ):
            sequence = await _db_event(
                "next_sequence",
                business_store.next_sequence,
                request.user_id,
                thread_id,
                input_summary={"thread_id": thread_id},
            )
            await _db_event(
                "create_run",
                business_store.create_run,
                run_id,
                request.user_id,
                thread_id,
                request.metadata,
                input_summary={"metadata_keys": sorted(request.metadata.keys())},
            )
            await _db_event(
                "save_user_message",
                business_store.save_message,
                run_id,
                request.user_id,
                thread_id,
                sequence,
                "user",
                stored_content(content),
                0,
                input_summary=_content_summary(content),
            )
        self._json_initialized = True
        usage = None
        try:
            with run_context(
                run_id=run_id,
                user_id=request.user_id,
                thread_id=thread_id,
            ):
                content = await self.prepare_attachments(content, request, thread_id, sequence, active_skill_ids)
                content = await self.prepare_documents(content, request, thread_id, sequence, active_skill_ids)
                await _preflight_images(content)
                guard_result = await _model_guard_event(
                    self.model_guard.check,
                    content,
                    input_summary={
                        "mode": "json",
                        "agent_role": agent_role,
                        "custom_agent_prompt": bool(agent_prompt),
                        "context_version": context_version,
                        **_content_summary(content),
                    },
                )
                if guard_result["blocked"]:
                    message = guard_result["message"]
                    await _db_event(
                        "save_trace_messages",
                        business_store.save_trace_messages,
                        run_id,
                        request.user_id,
                        thread_id,
                        sequence,
                        [],
                        input_summary=_trace_summary([]),
                    )
                    await _db_event(
                        "save_assistant_message",
                        business_store.save_message,
                        run_id,
                        request.user_id,
                        thread_id,
                        sequence,
                        "assistant",
                        [{"type": "text", "text": message}],
                        1000,
                        input_summary={"text_length": len(message), "blocked_by_model_guard": True},
                    )
                    await self.sync_sandbox()
                    await _db_event(
                        "complete_run",
                        business_store.complete_run,
                        run_id,
                        message,
                        empty_usage(),
                        input_summary={"usage": empty_usage(), "blocked_by_model_guard": True},
                    )
                    log_agent_event(
                        event_type="run",
                        event_name="run_json",
                        status="completed",
                        output_summary={"text_length": len(message), "blocked_by_model_guard": True},
                    )
                    return RunResponse(
                        run_id=run_id,
                        user_id=request.user_id,
                        thread_id=thread_id,
                        status="completed",
                        message=message,
                        usage=Usage(**empty_usage()),
                    )
                result = await _agent_invoke_event(
                    self.agent.ainvoke,
                    model_messages(agent_role, agent_prompt, content),
                    request.user_id,
                    thread_id,
                    context_version,
                    active_skill_ids,
                    input_summary={
                        "mode": "json",
                        "agent_role": agent_role,
                        "custom_agent_prompt": bool(agent_prompt),
                        "context_version": context_version,
                        **_content_summary(content),
                    },
                )
                usage = Usage(**result.get("usage", {})).model_dump()
                trace_messages = result.get("trace_messages", [])
                await _db_event(
                    "save_trace_messages",
                    business_store.save_trace_messages,
                    run_id,
                    request.user_id,
                    thread_id,
                    sequence,
                    trace_messages,
                    input_summary=_trace_summary(trace_messages),
                )
                artifacts = _artifacts_from_trace_messages(trace_messages)
                result["message"] = delivered_message(result["message"], artifacts)
                assistant_content = _assistant_content(result["message"], artifacts)
                await _db_event(
                    "save_assistant_message",
                    business_store.save_message,
                    run_id,
                    request.user_id,
                    thread_id,
                    sequence,
                    "assistant",
                    assistant_content,
                    1000,
                    input_summary={"text_length": len(result["message"]), "artifact_count": len(artifacts)},
                )
                await self.sync_sandbox()
                await _db_event(
                    "complete_run",
                    business_store.complete_run,
                    run_id,
                    result["message"],
                    usage,
                    input_summary={"usage": usage},
                )
                log_agent_event(
                    event_type="run",
                    event_name="run_json",
                    status="completed",
                    output_summary={
                        "text_length": len(result["message"]),
                        "usage": usage,
                    },
                )
            return RunResponse(
                run_id=run_id,
                user_id=request.user_id,
                thread_id=thread_id,
                status="completed",
                message=result["message"],
                usage=Usage(**usage),
                todos=result.get("todos", []),
                artifacts=artifacts,
            )
        except Exception as exc:
            if usage is None:
                usage = getattr(self.agent, "invoke_usage", None) or empty_usage()
            with run_context(
                run_id=run_id,
                user_id=request.user_id,
                thread_id=thread_id,
            ):
                log_agent_event(event_type="run", event_name="run_json", status="failed", error=exc,
                                output_summary={"usage": usage})
                error_info = classify_run_error(exc)
                error = await _db_event(
                    "fail_run",
                    business_store.fail_run,
                    run_id,
                    error_info["code"],
                    error_info["message"],
                    error_info["retryable"],
                    usage,
                    input_summary={"code": error_info["code"]},
                )
            if error is None:
                raise asyncio.CancelledError("本轮已请求停止")
            return RunResponse(
                run_id=run_id,
                user_id=request.user_id,
                thread_id=thread_id,
                status="failed",
                usage=Usage(**usage),
                error=error,
            )

    async def run_stream(self, request: RunRequest) -> AsyncIterator[tuple[str, dict[str, Any]]]:
        await self.prepare_run(request)
        clock = Timing()
        milestones = []
        plan = PlanTimings()
        status = "interrupted"
        terminal = None
        try:
            async with aclosing(self._run_stream(request)) as stream:
                async for event, data in stream:
                    if event == "message.delta" and not milestones and data["text"].strip():
                        milestones.append(clock.record("run", "run.first_text", "completed"))
                    elif event == "plan.updated":
                        plan.update(data["todos"])
                    elif event in {"run.completed", "run.failed", "run.cancelled"}:
                        status = data["status"]
                        terminal = clock.record("run", "run.execution", status, input_summary={"mode": "stream"})
                    yield event, data
        except BaseException as exc:
            status = timing_status(exc)
            raise
        finally:
            try:
                await self.finish_run()
            finally:
                terminal = terminal or clock.record("run", "run.execution", status, input_summary={"mode": "stream"})
                with run_context(run_id=self._run_guard.run_id, user_id=request.user_id,
                                 thread_id=self._run_guard.thread["thread_id"]):
                    await save_timings([*milestones, *plan.finish(status), terminal])

    async def initialize_stream(self, request: RunRequest):
        if self._stream_initial is not None:
            return self._stream_initial
        thread = self._run_guard.thread
        run_id = self._run_guard.run_id
        thread_id = thread["thread_id"]
        content = _content(request)
        await _attach_request_context(run_id, request.user_id, thread_id)
        with run_context(
            run_id=run_id,
            user_id=request.user_id,
            thread_id=thread_id,
        ):
            sequence = await _db_event(
                "next_sequence",
                business_store.next_sequence,
                request.user_id,
                thread_id,
                input_summary={"thread_id": thread_id},
            )
            await _db_event(
                "create_run",
                business_store.create_run,
                run_id,
                request.user_id,
                thread_id,
                request.metadata,
                input_summary={"metadata_keys": sorted(request.metadata.keys())},
            )
            await _db_event(
                "save_user_message",
                business_store.save_message,
                run_id,
                request.user_id,
                thread_id,
                sequence,
                "user",
                stored_content(content),
                0,
                input_summary=_content_summary(content),
            )

        self._stream_initial = (thread, sequence, content)
        return self._stream_initial

    async def _run_stream(self, request: RunRequest) -> AsyncIterator[tuple[str, dict[str, Any]]]:
        thread, sequence, content = await self.initialize_stream(request)
        run_id = self._run_guard.run_id
        thread_id = thread["thread_id"]
        context_version = int(thread["context_version"])
        agent_role = thread.get("agent_role")
        agent_prompt = thread.get("agent_prompt")
        active_skill_ids = list(thread.get("active_skill_ids") or [])

        usage = self._stream_usage = empty_usage()
        yield "run.started", {"run_id": run_id, "user_id": request.user_id, "thread_id": thread_id, "status": "running"}

        chunks: list[str] = []
        delivery_text = DeliveryText()
        trace_messages: list[dict[str, Any]] = []
        artifacts: list[dict[str, Any]] = []
        todos: list[dict[str, str]] = []
        try:
            with run_context(
                run_id=run_id,
                user_id=request.user_id,
                thread_id=thread_id,
            ):
                content = await self.prepare_attachments(content, request, thread_id, sequence, active_skill_ids)
                attachments = [block for block in stored_content(content) if block.get("attachment_id")]
                if attachments:
                    yield "attachments.imported", {"run_id": run_id, "thread_id": thread_id,
                                                    "attachments": attachments}
                if parsing_enabled(get_settings()) and any(is_document(block) for block in content):
                    yield "attachments.parsing", {"run_id": run_id, "thread_id": thread_id,
                        "attachments": [b for b in _document_status(content, "processing") if is_document(b)]}
                    try:
                        content = await self.prepare_documents(content, request, thread_id, sequence, active_skill_ids)
                    except Exception as exc:
                        from app.errors import AppError
                        message = exc.message if isinstance(exc, AppError) else "文档解析失败，请重试"
                        yield "attachments.parse_failed", {"run_id": run_id, "thread_id": thread_id,
                            "attachments": [b for b in _document_status(content, "failed", message) if is_document(b)]}
                        raise
                    yield "attachments.parsed", {"run_id": run_id, "thread_id": thread_id,
                        "attachments": [b for b in stored_content(content) if is_document(b)]}
                await _preflight_images(content)
                guard_result = await _model_guard_event(
                    self.model_guard.check,
                    content,
                    input_summary={
                        "mode": "stream",
                        "agent_role": agent_role,
                        "custom_agent_prompt": bool(agent_prompt),
                        "context_version": context_version,
                        **_content_summary(content),
                    },
                )
                if guard_result["blocked"]:
                    message = guard_result["message"]
                    chunks.append(message)
                    yield "message.delta", {"run_id": run_id, "text": message}
                    await _db_event(
                        "save_trace_messages",
                        business_store.save_trace_messages,
                        run_id,
                        request.user_id,
                        thread_id,
                        sequence,
                        trace_messages,
                        input_summary=_trace_summary(trace_messages),
                    )
                    await _db_event(
                        "save_assistant_message",
                        business_store.save_message,
                        run_id,
                        request.user_id,
                        thread_id,
                        sequence,
                        "assistant",
                        [{"type": "text", "text": message}],
                        1000,
                        input_summary={"text_length": len(message), "blocked_by_model_guard": True},
                    )
                    await self.sync_sandbox()
                    await _db_event(
                        "complete_run",
                        business_store.complete_run,
                        run_id,
                        message,
                        usage,
                        input_summary={"usage": usage, "blocked_by_model_guard": True},
                    )
                    log_agent_event(
                        event_type="run",
                        event_name="run_stream",
                        status="completed",
                        output_summary={"text_length": len(message), "usage": usage, "blocked_by_model_guard": True},
                    )
                    yield "run.completed", RunResponse(
                        run_id=run_id,
                        user_id=request.user_id,
                        thread_id=thread_id,
                        status="completed",
                        message=message,
                        usage=Usage(**usage),
                    ).model_dump(mode="json")
                    return
                stream_start = perf_counter()
                log_agent_event(
                    event_type="model",
                    event_name="agent.stream",
                    status="started",
                    input_summary={
                        "mode": "stream",
                        "agent_role": agent_role,
                        "custom_agent_prompt": bool(agent_prompt),
                        "context_version": context_version,
                        **_content_summary(content),
                    },
                )
                try:
                    async with aclosing(self.agent.astream_events(
                        model_messages(agent_role, agent_prompt, content),
                        request.user_id,
                        thread_id,
                        context_version,
                        active_skill_ids,
                    )) as agent_events:
                        async for event in agent_events:
                            if event["type"] == "text":
                                text = delivery_text.feed(event["text"])
                                if not text:
                                    continue
                                chunks.append(text)
                                yield "message.delta", {"run_id": run_id, "text": text}
                            elif event["type"] == "trace":
                                trace_messages.append(event["message"])
                                tool_event = tool_trace_sse_event(run_id, event["message"])
                                if tool_event:
                                    yield tool_event
                                for artifact in artifacts_from_tool_trace(event["message"]):
                                    artifacts.append(artifact)
                                    delivery_text.files.update(downloads([artifact]))
                                    yield "artifact.created", {
                                        "run_id": run_id,
                                        "tool_call_id": _tool_call_id(event["message"]),
                                        "artifact": artifact,
                                    }
                            elif event["type"] == "plan":
                                todos = event["todos"]
                                yield "plan.updated", {"run_id": run_id, "thread_id": thread_id, "todos": todos}
                            elif event["type"] == "usage":
                                add_usage(usage, event["usage"])
                            elif event["type"] == "usage_total":
                                usage.update(event["usage"])
                except Exception as exc:
                    log_agent_event(
                        event_type="model",
                        event_name="agent.stream",
                        status="failed",
                        duration_ms=duration_ms(stream_start),
                        error=exc,
                    )
                    raise
                log_agent_event(
                    event_type="model",
                    event_name="agent.stream",
                    status="completed",
                    duration_ms=duration_ms(stream_start),
                    output_summary={
                        "text_length": sum(len(chunk) for chunk in chunks),
                        "trace": _trace_summary(trace_messages),
                        "usage": usage,
                    },
                )

            tail = delivery_text.finish()
            if tail:
                chunks.append(tail)
                yield "message.delta", {"run_id": run_id, "text": tail}
            message = "".join(chunks)
            assistant_content = _assistant_content(message, artifacts)
            with run_context(
                run_id=run_id,
                user_id=request.user_id,
                thread_id=thread_id,
            ):
                await _db_event(
                    "save_trace_messages",
                    business_store.save_trace_messages,
                    run_id,
                    request.user_id,
                    thread_id,
                    sequence,
                    trace_messages,
                    input_summary=_trace_summary(trace_messages),
                )
                await _db_event(
                    "save_assistant_message",
                    business_store.save_message,
                    run_id,
                    request.user_id,
                    thread_id,
                    sequence,
                    "assistant",
                    assistant_content,
                    1000,
                    input_summary={"text_length": len(message), "artifact_count": len(artifacts)},
                )
                await self.sync_sandbox()
                await _db_event(
                    "complete_run",
                    business_store.complete_run,
                    run_id,
                    message,
                    usage,
                    input_summary={"usage": usage},
                )
                log_agent_event(
                    event_type="run",
                    event_name="run_stream",
                    status="completed",
                    output_summary={"text_length": len(message), "usage": usage},
                )
            yield "run.completed", RunResponse(
                run_id=run_id,
                user_id=request.user_id,
                thread_id=thread_id,
                status="completed",
                message=message,
                usage=Usage(**usage),
                todos=todos,
                artifacts=artifacts,
            ).model_dump(mode="json")
        except asyncio.CancelledError:
            # Persist the accumulated output before generator cleanup releases
            # the sandbox and session lock. Interrupted tool calls stay visible.
            await self._save_interrupted_stream(request, thread_id, sequence, chunks, trace_messages, artifacts, todos, usage)
            raise
        except Exception as exc:
            with run_context(
                run_id=run_id,
                user_id=request.user_id,
                thread_id=thread_id,
            ):
                log_agent_event(event_type="run", event_name="run_stream", status="failed", error=exc,
                                output_summary={"usage": usage})
                error_info = classify_run_error(exc)
                error = await _db_event(
                    "fail_run",
                    business_store.fail_run,
                    run_id,
                    error_info["code"],
                    error_info["message"],
                    error_info["retryable"],
                    usage,
                    input_summary={"code": error_info["code"]},
                )
            if error is None:
                await self._save_interrupted_stream(request, thread_id, sequence, chunks, trace_messages, artifacts, todos, usage)
                raise asyncio.CancelledError("本轮已请求停止")
            yield "run.failed", {
                "run_id": run_id,
                "status": "failed",
                "error": error,
                "todos": todos,
                "usage": usage,
            }

    async def _save_interrupted_stream(self, request, thread_id, sequence, chunks, trace_messages, artifacts, todos, usage):
        from app.agent import join_thread
        run_id = self._run_guard.run_id
        message = "".join(chunks)
        self._cancel_result = {"todos": todos, "artifacts": artifacts}
        await join_thread(business_store.save_trace_messages, run_id, request.user_id, thread_id, sequence, trace_messages)
        if message or artifacts:
            await join_thread(business_store.save_message, run_id, request.user_id, thread_id,
                              sequence, "assistant", _assistant_content(message, artifacts), 1000)
        await join_thread(business_store.save_run_progress, run_id, message, usage)

    async def messages(self, user_id: str, thread_id: str, page: int, page_size: int) -> ThreadMessagesResponse:
        thread = await to_thread(business_store.get_thread, user_id, thread_id)
        if not thread:
            raise_thread_not_found()
        # Observe status first so a concurrent completion cannot leave an
        # incomplete history page with no live subscription.
        from app.run_events import run_event_store
        latest = await to_thread(run_event_store.latest_run, user_id, thread_id)
        run_status = latest["status"] if latest else None
        active_id = latest["run_id"] if run_status in {"running", "cancelling"} else None
        rows, total = await to_thread(business_store.paged_conversations, user_id, thread_id, page, page_size)
        for row in rows:
            content = (row.get("assistant") or {}).get("content", [])
            files = downloads(content)
            if files:
                for block in content:
                    if block.get("type") == "text":
                        block["text"] = repair_links(block.get("text"), files)
                for event in row.get("events", []):
                    if event["event"] == "message.delta":
                        data = event["data"]
                        data["text"] = repair_links(data["text"], files)
        todos = await to_thread(runtime.get_todos, user_id, thread_id, int(thread["context_version"]))
        active_events = []
        if active_id and page == 1:
            # Bound the history payload. SSE delivers the remaining events and
            # owns terminal handling even if the run finished during this read.
            prefix = await to_thread(run_event_store.read, user_id, active_id, 0, 1000)
            for event in prefix:
                if event["event"] in {"run.completed", "run.failed", "run.cancelled"}:
                    break
                active_events.append(event)
        pages = (total + page_size - 1) // page_size if total else 0
        return ThreadMessagesResponse(
            user_id=user_id,
            thread_id=thread_id,
            page=page,
            page_size=page_size,
            total_pages=pages,
            total_messages=total,
            has_more=page < pages,
            messages=_omit_inline_base64(rows),
            todos=todos,
            run_status=run_status,
            active_run_id=active_id,
            active_run_events=_omit_inline_base64(active_events),
        )


def _omit_inline_base64(value: Any) -> Any:
    """Remove inline binary payloads from a copy of the message history."""
    if isinstance(value, list):
        return [_omit_inline_base64(item) for item in value]
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            if isinstance(item, str):
                if key in {"base64", "b64_json"} or (key == "data" and value.get("type") == "base64"):
                    continue
                if key in {"url", "preview_url", "image_url", "uri"}:
                    if not _INLINE_BASE64_DATA_URL.match(item.lstrip()):
                        result[key] = item
                    continue
            result[key] = _omit_inline_base64(item)
        return result
    if isinstance(value, str):
        return _INLINE_BASE64_DATA_URL.sub("[内联数据已省略]", value)
    return value


def _document_status(content, status, error=None):
    return [{**block, "parsed_document": {"status": status, **({"error": error} if error else {})}}
            if is_document(block) else block for block in stored_content(content)]


def _content(request: RunRequest) -> list[dict[str, Any]]:
    return [block.model_dump(exclude_none=True) for block in request.content]


def _assistant_content(message: str, artifacts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    content: list[dict[str, Any]] = [{"type": "text", "text": message}]
    content.extend(
        {
            "type": artifact["type"],
            "artifact_id": artifact["artifact_id"],
            "metadata": artifact["metadata"],
        }
        for artifact in artifacts
    )
    return content


def _artifacts_from_trace_messages(trace_messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [artifact for message in trace_messages for artifact in artifacts_from_tool_trace(message)]


def _tool_call_id(message: dict[str, Any]) -> str | None:
    content = message.get("content")
    if not isinstance(content, list) or not content or not isinstance(content[0], dict):
        return None
    value = content[0].get("tool_call_id")
    return value if isinstance(value, str) else None


async def _attach_request_context(
    run_id: str | None,
    user_id: str | None,
    thread_id: str | None,
) -> None:
    request_id = current_request_id()
    if not request_id:
        return
    try:
        await to_thread(
            business_store.attach_api_request_context,
            request_id,
            run_id,
            user_id,
            thread_id,
        )
    except Exception as exc:
        log_agent_event(
            event_type="db",
            event_name="attach_api_request_context",
            status="failed",
            error=exc,
        )


async def _db_event(event_name: str, operation, *args, input_summary: dict[str, Any] | None = None):
    start_time = perf_counter()
    try:
        result = await to_thread(operation, *args)
        if event_name == "complete_run" and result is False:
            raise asyncio.CancelledError("本轮已请求停止")
    except Exception as exc:
        log_agent_event(
            event_type="db",
            event_name=event_name,
            status="failed",
            duration_ms=duration_ms(start_time),
            input_summary=input_summary,
            error=exc,
        )
        raise
    log_agent_event(
        event_type="db",
        event_name=event_name,
        status="completed",
        duration_ms=duration_ms(start_time),
        input_summary=input_summary,
    )
    return result


async def _agent_invoke_event(operation, messages, user_id: str, thread_id: str, context_version: int, active_skill_ids: list[str], input_summary):
    start_time = perf_counter()
    log_agent_event(
        event_type="model",
        event_name="agent.invoke",
        status="started",
        input_summary=input_summary,
    )
    try:
        result = await operation(messages, user_id, thread_id, context_version, active_skill_ids)
    except Exception as exc:
        log_agent_event(
            event_type="model",
            event_name="agent.invoke",
            status="failed",
            duration_ms=duration_ms(start_time),
            input_summary=input_summary,
            error=exc,
        )
        raise
    log_agent_event(
        event_type="model",
        event_name="agent.invoke",
        status="completed",
        duration_ms=duration_ms(start_time),
        output_summary={
            "text_length": len(result.get("message", "")),
            "trace": _trace_summary(result.get("trace_messages", [])),
            "usage": result.get("usage", {}),
        },
    )
    return result


async def _model_guard_event(operation, content: list[dict[str, Any]], input_summary):
    clock = Timing()
    log_agent_event(
        event_type="model",
        event_name="model_guard.check",
        status="started",
        input_summary={**input_summary, "started_at": clock.started_at.isoformat()},
    )
    status = "completed"
    output = None
    error = None
    try:
        result = await operation(content)
        output = {"blocked": result.get("blocked", False), "action": result.get("action", "allow")}
        return result
    except BaseException as exc:
        status = timing_status(exc)
        error = exc
        raise
    finally:
        _, _, _, elapsed, details, _ = clock.record("model", "model_guard.check", status, input_summary=input_summary)
        await to_thread(log_agent_event, event_type="model", event_name="model_guard.check",
                        status=status, duration_ms=elapsed, input_summary=details, output_summary=output, error=error)


async def _preflight_images(content):
    if any(block.get("type") == "image" for block in content):
        async with timed_step("stage", "images.preflight"):
            await to_thread(preflight_image_downloads, content)
    else:
        await to_thread(preflight_image_downloads, content)


def _content_summary(content: list[dict[str, Any]]) -> dict[str, Any]:
    text_length = sum(len(block.get("text", "")) for block in content if block.get("type") == "text")
    image_count = sum(1 for block in content if block.get("type") == "image")
    return {
        "content_blocks": len(content),
        "text_length": text_length,
        "image_count": image_count,
    }


def _trace_summary(trace_messages: list[dict[str, Any]]) -> dict[str, Any]:
    tool_calls = 0
    callbacks = 0
    tool_names: list[str] = []
    for message in trace_messages:
        role = message.get("role")
        content = message.get("content", [])
        if role == "tool_call":
            tool_calls += len(content)
        elif role == "tool_callback":
            callbacks += len(content)
        for item in content:
            if isinstance(item, dict) and item.get("tool_name"):
                tool_names.append(item["tool_name"])
    return {
        "messages": len(trace_messages),
        "tool_calls": tool_calls,
        "tool_callbacks": callbacks,
        "tool_names": sorted(set(tool_names)),
    }
