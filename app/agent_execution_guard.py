"""Invocation-local loop detection and admission against a shared run budget."""

import asyncio
import hashlib
import json
import logging
from collections import Counter
from contextvars import ContextVar
from threading import Lock
from time import monotonic
from uuid import uuid4

from langchain.agents.middleware import AgentMiddleware, ModelResponse
from langchain_core.messages import AIMessage, SystemMessage, ToolMessage

from app.config import Settings
from app.model_retry import ainvoke_with_retry, invoke_with_retry
from app.run_cancellation import check_cancelled
from app.errors import AppError, ErrorCode
from app.tool_sse import file_artifacts_from_tool_trace
from app.task_contract import parse_task_contract
from app.usage import usage_from_messages


DSML_CALLS = "<｜DSML｜ calls>"


logger = logging.getLogger(__name__)


def retry_request(request, correction):
    system = request.system_message or SystemMessage(content="")
    return request.override(system_message=system.model_copy(update={
        "content": [*system.content_blocks, {"type": "text", "text": "\n" + correction}],
    }))


current_guard = ContextVar("execution_guard", default=None)
PLAN_CHECK_CALLS = 5
PLAN_CHECK_SECONDS = 90
PLAN_GUIDANCE = (
    "本轮使用任务清单时，每完成一个阶段，在开始下一阶段前立即调用 write_todos，"
    "一次提交完整清单，将已核实完成的项标为 completed，当前项标为 in_progress，"
    "未开始的项保留 pending。不要等到最终交付时集中更新。"
    "以实际结果为准，失败或尚未核实的项不得标为完成。"
)
POLL_TOOLS = {"get_video_status", "list_subagent_tasks"}
DELIVERY_TOOLS = {"write_file", "edit_file", "execute", "publish_sandbox_files", "write_todos",
                  "read_file", "ls", "download_video"}


def digest(value):
    data = json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(data.encode()).digest()


def task_units(args):
    description = args.get("description", "")
    if not isinstance(description, str):
        return []
    try:
        contract = parse_task_contract(description)
    except ValueError:
        return []  # The native tool reports the validation error.
    if contract and contract.delivery == "file":
        # Output paths are relative to each child's private directory. Parallel
        # chunks can legitimately use identical output IDs and filenames.
        inputs = tuple(sorted({item.path for item in contract.inputs}))
        return [(args.get("subagent_type"), inputs, item.id, item.path) for item in contract.outputs]
    return [digest(args)]


class ExecutionGuard:
    def __init__(self, settings, run_id, *, child=False):
        self.child = child
        self.run_id = run_id
        self.lock = Lock()
        self.started = monotonic()
        self.local_limit = 0 if child else settings.max_tool_calls
        self.seconds = getattr(settings, "run_max_duration_seconds", Settings.run_max_duration_seconds)
        self.reserve = getattr(settings, "run_finalize_reserve_ratio", Settings.run_finalize_reserve_ratio)
        self.revisions = getattr(settings, "task_max_revision_rounds", Settings.task_max_revision_rounds)
        self.warning = getattr(settings, "tool_repeat_warning_threshold", Settings.tool_repeat_warning_threshold)
        self.block = getattr(settings, "tool_repeat_block_threshold", Settings.tool_repeat_block_threshold)
        self.calls = self.total = self.tokens = self.tasks = 0
        self.plan_snapshot = None
        self.plan_check_at = self.started
        self.plan_check_calls = 0
        self.units = Counter()
        self.last = None
        self.recent_child_writes = []
        self.progress_path = None
        self.output_paths = set()
        self.repeats = 0
        self.denials = 0
        self.reason = ""
        self.saved = set()
        self.report_pending = False
        self.retried_dsml = False
        self.completed_tasks = {}
        self.pending_tasks = set()
        self.interrupted = False
        self.forced_handoff = False
        self.active = False
        self.delivery_until = None
        self.stop_signature = None

    def account(self, *, tool=False, tokens=0):
        """Serialize admission across API workers. Never hold a row lock during a tool."""
        from app.business_store import business_store

        if not self.run_id or business_store.pool is None:
            self.total += int(tool)
            self.tokens += tokens
            return True
        with business_store.connection() as conn:
            if not tool and not tokens:
                row = conn.execute("""
                    SELECT budget_tools, budget_tokens, extract(epoch FROM clock_timestamp()-created_at) AS elapsed
                    FROM agent_runs WHERE run_id=%s
                """, (self.run_id,)).fetchone()
            else:
                row = conn.execute("""
                    UPDATE agent_runs SET budget_tools=budget_tools+%s, budget_tokens=budget_tokens+%s
                    WHERE run_id=%s AND (NOT %s OR (
                        status='running'
                        AND (%s<=0 OR clock_timestamp()-created_at < %s * interval '1 second')))
                    RETURNING budget_tools, budget_tokens, extract(epoch FROM clock_timestamp()-created_at) AS elapsed
                """, (int(tool), tokens, self.run_id, tool, self.seconds, self.seconds)).fetchone()
        if not row:
            self.reason = "整轮预算已用尽或运行已停止"
            return False
        self.total, self.tokens = row["budget_tools"], row["budget_tokens"]
        self.started = monotonic() - float(row["elapsed"])
        return True

    def fraction(self):
        return max((used / limit for used, limit in (
            (self.calls, self.local_limit),
            (monotonic() - self.started, self.seconds)
        ) if limit > 0), default=0)

    def closing(self):
        return self.delivery_until is not None or self.fraction() >= 1 - self.reserve

    def plan_reminder(self, todos):
        # Compare graph state at model boundaries, after parallel tools have settled.
        snapshot = tuple((item.get("content"), item.get("status")) for item in todos)
        now = monotonic()
        if snapshot != self.plan_snapshot:
            self.plan_snapshot = snapshot
            self.plan_check_at = now
            self.plan_check_calls = self.calls
            return ""
        if not any(status in {"pending", "in_progress"} for _, status in snapshot):
            return ""
        if (self.calls - self.plan_check_calls < PLAN_CHECK_CALLS
                and now - self.plan_check_at < PLAN_CHECK_SECONDS):
            return ""
        self.plan_check_at = now
        self.plan_check_calls = self.calls
        return ("请立即核对本轮任务进度。若实际阶段已变化，先调用 write_todos 同步完整清单，"
                "再继续工作。若进度未变，无需重复提交。")

    def prepare(self, request):
        self.active = True
        # Refresh after delegation (including other processes). A standalone
        # main graph already has the latest counters from its own admissions.
        if self.child or self.calls == 0 or self.tasks:
            self.account()
        ratio = self.fraction()
        if self.delivery_until is not None and self.calls >= self.delivery_until:
            self.reason = "重复调用后的收尾额度已用尽"
        if ratio >= 1:
            self.reason = "本轮执行预算已用尽"
        elapsed = int(monotonic() - self.started)
        text = f"已用时 {elapsed} 秒，主子任务合计 {self.total} 次工具调用、{self.tokens} tokens。"
        if self.seconds > 0:
            text += f"整轮时间剩余 {max(0, self.seconds - elapsed)}/{self.seconds} 秒。"
        if not self.child:
            text += f"已尝试派发 {self.tasks} 次，单元最多返工 {self.revisions} 轮。"
            if self.local_limit > 0:
                text += f"主任务工具剩余 {self.local_limit - self.calls}/{self.local_limit} 次。"
        if self.progress_path and self.output_paths <= self.saved and self.progress_path not in self.saved:
            text += f"交付文件已保存，请核对后立即用 edit_file 更新 {self.progress_path}，避免重复写入成果。"
        if self.report_pending:
            text += "评估报告尚未发布，请合并章节、渲染并通过 publish_sandbox_files 交付 Markdown 和 PDF。"
        if self.repeats >= self.warning:
            text += "连续调用产生相同结果，请复用已有结果，改变处理方式。"
        tools = request.tools
        if self.reason:
            text += self.reason + "。仅用文字交接已保存成果、未完成项与续做位置，禁止宣称未核查内容已完成。"
            tools = []
        elif self.closing():
            if self.delivery_until is not None:
                text += f"检测到重复操作，最多再用 {self.delivery_until - self.calls} 次工具。"
            text += "进入收尾阶段，停止扩写和返工，保存当前最佳版本与进度，合并并发布已核实成果，说明缺口。"
            tools = [t for t in tools if getattr(t, "name", None) in DELIVERY_TOOLS]
        elif ratio >= 0.6:
            text += "预算已消耗六成以上，减少重复检查，预留保存和发布额度。"
        if not self.child and any(getattr(t, "name", None) == "write_todos" for t in tools):
            text += PLAN_GUIDANCE + self.plan_reminder(request.state.get("todos") or [])
        system = request.system_message or SystemMessage(content="")
        return request.override(system_message=system.model_copy(update={
            "content": [*system.content_blocks, {"type": "text", "text": "\n\n" + text}],
        }), tools=tools, tool_choice=request.tool_choice if tools else None)

    def needs_retry(self, response):
        for message in response.result:
            if isinstance(message, AIMessage) and DSML_CALLS in message.text:
                if self.retried_dsml or message.tool_calls or self.reason:
                    raise AppError(ErrorCode.MODEL_PROVIDER_FAILED, "模型工具指令格式异常，未能继续执行", retryable=True)
                self.retried_dsml = True
                return True
        return False

    def check_delivery(self):
        if self.forced_handoff:
            raise AppError(ErrorCode.TOOL_CALL_FAILED,
                           self.reason + "，本轮未完成交付，请从已有进度继续。", retryable=True)
        if self.report_pending:
            raise AppError(ErrorCode.TOOL_CALL_FAILED, "剧本评估报告尚未完整发布，请继续合并并交付 Markdown 和 PDF", retryable=True)

    def finish_model(self, response):
        tokens = usage_from_messages(response.result)["total_tokens"]
        if tokens:
            self.account(tokens=tokens)
        if self.reason and (any(getattr(m, "tool_calls", None) for m in response.result)
                            or not any(getattr(m, "text", "") for m in response.result)):
            self.interrupted = True
            self.forced_handoff = True
            text = self.reason + "，已停止调用工具。当前成果尚需核查，请从已有进度继续。"
            if self.saved:
                text += "\n已保存路径：\n" + "\n".join(sorted(self.saved)[:30])
            return ModelResponse(result=[AIMessage(content=text)])
        return response

    def admit(self, call):
        name, args = call["name"], call["args"]
        units = task_units(args) if name == "task" else []
        key = digest(args) if name == "task" else None
        with self.lock:
            if self.reason or self.fraction() >= 1:
                return self.reason or "本轮执行预算已用尽"
            if self.delivery_until is not None:
                if self.calls >= self.delivery_until or self.stop_signature == digest([name, call["args"]]):
                    return "已停止重复调用，请用已有成果收尾"
            if self.closing() and name not in DELIVERY_TOOLS:
                return "已进入收尾阶段，请保存并交付现有成果"
            if name == "task":
                if key in self.completed_tasks:
                    return self.completed_tasks[key]
                if key in self.pending_tasks:
                    return "本批已派发相同任务，请等待已有结果"
                if any(self.units[key] >= 1 + self.revisions for key in units):
                    return "交付单元已达返工上限，请复用已有成果，仅派发缺失单元"
            if not self.account(tool=True):
                return self.reason
            self.calls += 1
            if name == "task":
                self.pending_tasks.add(key)
                self.tasks += 1
                self.units.update(units)
        return None

    def blocked(self, call, reason):
        with self.lock:
            self.denials += 1
            reused = isinstance(reason, dict)
            if self.denials >= 2:
                self.reason = "重复派发已完成任务" if reused else reason
            if reused:
                return ToolMessage(content=json.dumps(reason, ensure_ascii=False),
                                   name=call["name"], tool_call_id=call["id"])
            self.interrupted = True
        return ToolMessage(content=reason + "，本次调用未执行。", status="error",
                           name=call["name"], tool_call_id=call["id"],
                           additional_kwargs={"execution_blocked": True})

    def observe(self, call, result):
        name = call["name"]
        message = result
        update = getattr(result, "update", None)
        if isinstance(update, dict) and update.get("messages"):
            message = update["messages"][-1]
        content = getattr(message, "content", None)
        error = getattr(message, "status", None) == "error"
        payload = None
        if name in {"task", "publish_sandbox_files"} and isinstance(content, str):
            try:
                payload = json.loads(content)
            except ValueError:
                payload = None
            if name == "task" and isinstance(payload, dict) and payload.get("status") == "failed":
                error, content = True, payload.get("error")
        signature = digest([name, None if error else call["args"], content])
        with self.lock:
            self.denials = 0
            if name == "task":
                key = digest(call["args"])
                self.pending_tasks.discard(key)
                if isinstance(payload, dict):
                    files = payload.get("files") or []
                    self.saved.update(f["path"] for f in files if isinstance(f, dict) and isinstance(f.get("path"), str))
                    if payload.get("status") == "completed" and files:
                        self.completed_tasks[key] = {"status": "completed", "reused": True,
                                                     "task_id": payload.get("task_id"), "files": files,
                                                     "result": payload.get("result")}
            if name in POLL_TOOLS or content is None:
                self.last, self.repeats = None, 0
                return result
            if name in {"write_file", "edit_file"} and not error:
                path = call["args"].get("file_path")
                if isinstance(path, str):
                    self.saved.add(path)
                    if not self.child and path.startswith("/workspace/script-evaluation/") and path.endswith(".md"):
                        self.report_pending = True
            if (not self.child and name == "execute"
                    and "/skills/input-script-evaluation/scripts/render_report.py" in str(call["args"].get("command", ""))):
                self.report_pending = True
            if name == "publish_sandbox_files" and self.report_pending and not error:
                record = {"tool_name": name, "result": getattr(message, "artifact", None) or payload}
                files = file_artifacts_from_tool_trace({"role": "tool_callback", "content": [record]})
                names = [str(item["metadata"]["file_name"]).lower() for item in files]
                if any(name.endswith(".md") for name in names) and any(name.endswith(".pdf") for name in names):
                    self.report_pending = False
            self.repeats = self.repeats + 1 if signature == self.last else 1
            self.last = signature
            # Interleaved reads used to reset detection of identical subtask writes.
            if self.child and name == "write_file" and not error:
                self.recent_child_writes.append(signature)
                self.recent_child_writes = self.recent_child_writes[-6:]
                if self.recent_child_writes.count(signature) >= 3:
                    self.repeats = max(self.repeats, self.block)
            if self.repeats >= (3 if error else self.block):
                if self.saved and self.delivery_until is None:
                    self.stop_signature = digest([name, call["args"]])
                    self.delivery_until = self.calls + 5
                else:
                    self.reason = "工具连续返回相同错误" if error else "工具连续返回相同结果"
        return result


def _retry_correction(response, guard, retried):
    # Validate the complete batch before dispatch or budget hooks see any call.
    for message in response.result:
        if not isinstance(message, AIMessage):
            continue
        if message.invalid_tool_calls:
            logger.warning("Invalid tool arguments: message_id=%s count=%d retried=%s",
                           message.id, len(message.invalid_tool_calls), retried)
            if retried:
                raise AppError(ErrorCode.MODEL_PROVIDER_FAILED,
                               "模型重试后工具参数仍无效，本批工具未执行，请重试", retryable=True)
            return ("上次工具参数不是有效 JSON，整批未执行。请通过原生 tool_calls 重新提交完整调用，"
                    "核对对象与数组的闭合、字段层级和字符串转义。工具成功前不得标记任务完成。")
        for index, call in enumerate(message.tool_calls):
            name = call.get("name")
            if not isinstance(name, str) or not name.strip():
                logger.warning("Missing tool name: message_id=%s index=%d retried=%s",
                               message.id, index, retried)
                if retried:
                    raise AppError(ErrorCode.MODEL_PROVIDER_FAILED,
                                   "模型重试后仍缺少工具名称，本批工具未执行，请重试", retryable=True)
                return "上次工具名称为空，整批未执行。请通过原生 tool_calls 重新提交完整调用，填写工具名称、ID 和参数。"
            # Use the same ID for persisted calls, tool results and rejections.
            key = call.get("id")
            if not isinstance(key, str) or not key.strip():
                logger.warning("Missing tool ID: message_id=%s index=%d", message.id, index)
                call["id"] = f"call_{uuid4().hex}"
    if guard and guard.needs_retry(response):
        if retried:
            raise AppError(ErrorCode.MODEL_PROVIDER_FAILED, "模型工具指令格式异常，未能继续执行", retryable=True)
        return "上次工具指令被当作正文，未执行。请通过原生 tool_calls 重新调用所需工具，禁止在正文输出 DSML。"
    return None


class ExecutionMiddleware(AgentMiddleware):
    def wrap_model_call(self, request, handler):
        guard = current_guard.get()
        prepared = guard.prepare(request) if guard else request
        retried = False
        while True:
            check_cancelled()
            response = invoke_with_retry(handler, prepared)
            if guard:
                response = guard.finish_model(response)
            correction = _retry_correction(response, guard, retried)
            if not correction:
                return response
            prepared = retry_request(prepared, correction)
            retried = True

    async def awrap_model_call(self, request, handler):
        guard = current_guard.get()
        prepared = await asyncio.to_thread(guard.prepare, request) if guard else request
        retried = False
        while True:
            check_cancelled()
            response = await ainvoke_with_retry(handler, prepared)
            if guard:
                response = await asyncio.to_thread(guard.finish_model, response)
            correction = _retry_correction(response, guard, retried)
            if not correction:
                return response
            prepared = retry_request(prepared, correction)
            retried = True

    def wrap_tool_call(self, request, handler):
        guard = current_guard.get()
        if guard is None:
            return handler(request)
        call = request.tool_call
        reason = guard.admit(call)
        if reason:
            return guard.blocked(call, reason)
        return guard.observe(call, handler(request))

    async def awrap_tool_call(self, request, handler):
        guard = current_guard.get()
        if guard is None:
            return await handler(request)
        call = request.tool_call
        reason = await asyncio.to_thread(guard.admit, call)
        if reason:
            return guard.blocked(call, reason)
        return guard.observe(call, await handler(request))
