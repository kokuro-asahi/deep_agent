"""Invocation-local loop detection and admission against a shared run budget."""

import asyncio
import hashlib
import json
import logging
import re
from collections import Counter
from contextvars import ContextVar
from threading import Lock
from time import monotonic
from uuid import uuid4

from langchain.agents.middleware import AgentMiddleware, ModelResponse
from langchain_core.messages import AIMessage, SystemMessage, ToolMessage

from app.config import Settings
from app.skills import SkillRegistry
from app.model_retry import ainvoke_with_retry, invoke_with_retry
from app.run_cancellation import check_cancelled
from app.errors import AppError, ErrorCode
from app.tool_sse import file_artifacts_from_tool_trace
from app.task_contract import parse_task_contract
from app.usage import usage_from_messages


_DSML_PREFIXES = ("<|DSML|", "</|DSML|", "<tool_call>", "</tool_call>")


def dsml_offset(text: str) -> int:
    """Detect leaked DSML and XML tool tags, preserving original offsets."""
    normalized = text.replace("｜", "|")
    return min((pos for prefix in _DSML_PREFIXES if (pos := normalized.find(prefix)) >= 0), default=-1)


def is_partial_dsml_prefix(text: str) -> bool:
    normalized = text.replace("｜", "|")
    return any(prefix.startswith(normalized) for prefix in _DSML_PREFIXES)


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
NOVEL_DIR = "/workspace/novel-adaptation/"
NOVEL_PDF_SUFFIX = "影视化改编开发评估报告.pdf"
NOVEL_FILES = {NOVEL_PDF_SUFFIX, "全书情节点完整清单.md", "原著名场面完整摘录.md"}
POLL_TOOLS = {"get_video_status", "list_subagent_tasks"}
DELIVERY_TOOLS = {"write_file", "edit_file", "batch_edit_file", "execute", "publish_sandbox_files", "write_todos",
                  "read_file", "ls", "download_video"}


def novel_command_error(command):
    inline = re.search(r"\bpython(?:3(?:\.\d+)?)?\s+(?:-c\b|(?:-\s*)?<<)", command)
    long_text = len(re.findall(r"[一-鿿]", command)) >= 100
    heredoc = re.search(r"""<<-?\s*['"]?(\w+)""", command)
    if heredoc and (inline or re.search(r"\.py\b", command)):
        if long_text or heredoc[1] not in command.splitlines()[1:]:
            return ("Python here-document 含长正文或缺少结束标记，请用 write_file 或 "
                    "edit_file 保存正文和独立脚本。修改 JSON 请直接使用 edit_file")
    if inline and (long_text or
                   (".json" in command and re.search(r"json\.dump\s*\(|(?:write_text|\.write)\s*\(", command))):
        return ("请用 edit_file 修改 JSON，长正文先用 write_file 保存。"
                "需要批量处理时运行独立脚本，不要反复执行内联 Python")


# Only duplicate literal paths. Never evaluate shell expansions twice.
_PATH = r"""(?:[\w./-]+|'[\w ./-]+'|"[\w ./-]+")"""
_SCRIPT = re.compile(
    rf"^(?:\s*cd\s+{_PATH}\s*&&\s*)?\s*(?P<python>python(?:3(?:\.\d+)?)?)\s+"
    rf"(?P<path>{_PATH})(?=\s|$)"
)


def checked_script_request(request, guard):
    call = request.tool_call
    if not guard.novel or call["name"] != "execute":
        return request
    args = call["args"]
    command = args.get("command", "")
    match = _SCRIPT.match(command)
    if not match or not match["path"].strip("'\"").endswith(".py"):
        return request
    # Skill directories can be read-only, so compile without writing a pyc.
    check = (f"{match['python']} -I -S -c 'import sys; p=sys.argv[1]; "
             f'compile(open(p,"rb").read(),p,"exec")\' {match["path"]} && ')
    start = match.start("python")
    args = {**args, "command": command[:start] + check + command[start:]}
    return request.override(tool_call={**call, "args": args})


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
    def __init__(self, settings, run_id, *, child=False, active_skill_ids=None, user_text=""):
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
        self.novel = "小说改编开发助手" in (active_skill_ids or ())
        self.novel_paused = bool(re.search(
            r"^(?:请|麻烦)?(?:先)?(?:暂停|停止|取消|停一下|不要继续|别继续|只看进度|只查进度|不用生成报告)",
            user_text.strip()))
        self.novel_edit = None
        self.novel_edit_count = 0
        self.progress_path = None
        self.output_paths = set()
        self.repeats = 0
        self.denials = 0
        self.reason = ""
        self.saved = set()
        self.deliveries = {}
        if not child and (active_skill_ids is None or active_skill_ids):
            for skill in SkillRegistry(settings).list():
                if skill.delivery_files and (active_skill_ids is None or skill.id in active_skill_ids):
                    self.deliveries[skill.delivery_dir] = (skill.path, set(skill.delivery_files))
        self.pending_files = set()
        self.delivery_retries = 0
        self.format_errors = FormatErrors(settings)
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
        if self.pending_files:
            text += self.delivery_reminder()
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
        if self.repeats >= self.warning or self.stop_signature or self.reason:
            if tools:
                text += ("连续调用产生相同结果。禁止再次提交相同调用，复用已有结果或改用其他方法。"
                         "如确需工具，本轮只允许通过原生 tool_calls 提交一个当前可用的工具，"
                         "参数必须是符合工具定义的完整 JSON 对象。")
            else:
                text += "当前已禁用工具。只能用纯文本回复，禁止输出 tool_calls 或模拟工具调用。"
            text += "严禁在正文或代码块中输出 DSML、XML 工具标签或工具调用 JSON。"
        system = request.system_message or SystemMessage(content="")
        return request.override(system_message=system.model_copy(update={
            "content": [*system.content_blocks, {"type": "text", "text": "\n\n" + text}],
        }), tools=tools, tool_choice=request.tool_choice if tools else None)

    def check_delivery(self):
        if self.forced_handoff:
            raise AppError(ErrorCode.TOOL_CALL_FAILED,
                           self.reason + "，本轮未完成交付，请从已有进度继续。", retryable=True)
        if self.pending_files:
            raise AppError(ErrorCode.TOOL_CALL_FAILED, "成果尚未完整发布，缺少有效发布回执：" +
                           ", ".join(sorted(self.pending_files)), retryable=True)

    def delivery_reminder(self):
        return ("成果尚未完整发布，需要同一次 publish_sandbox_files 成功回执包含 " +
                ", ".join(sorted(self.pending_files)) +
                "。复用已完成的步骤，按技能要求补齐、校验、渲染并发布文件。禁止声称已交付。"
                "已保存路径：" + ", ".join(sorted(self.saved)[:20]))

    def retry_delivery(self, response):
        if not self.pending_files or any(getattr(m, "tool_calls", None) for m in response.result):
            return None
        if self.reason or self.fraction() >= 1 or self.delivery_retries >= 3:
            self.check_delivery()
        self.delivery_retries += 1
        return self.delivery_reminder()

    def finish_model(self, response):
        tokens = usage_from_messages(response.result)["total_tokens"]
        if tokens:
            self.account(tokens=tokens)
        if self.reason and (any(getattr(m, "tool_calls", None)
                                or (isinstance(m, AIMessage) and dsml_offset(m.text) >= 0)
                                for m in response.result)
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
            if self.novel and name == "execute":
                reason = novel_command_error(args.get("command", ""))
                if reason:
                    return reason
            if (self.novel and name == "execute" and self.novel_edit_count >= 2
                    and self.novel_edit[0] == digest(args)):
                return "同一报告修改已两次返回相同结果，请核对现有字段并改用 edit_file 批量修正，仅处理未解决的错误"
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

    def _starts_novel_delivery(self, name, args):
        # A plan, input inspection, preflight or status check may be the whole request.
        if self.novel_paused or NOVEL_DIR not in self.deliveries:
            return False
        if name == "publish_sandbox_files":
            return str(args.get("manifest_path", "")).startswith(NOVEL_DIR)
        if name in {"write_file", "edit_file", "batch_edit_file"}:
            path = str(args.get("file_path", ""))
            return path.startswith(NOVEL_DIR) and not path.endswith("/user_intent.json")
        if name == "task":
            return NOVEL_DIR in str(args.get("description", ""))
        if name == "execute":
            command = str(args.get("command", ""))
            skill_path, _ = self.deliveries[NOVEL_DIR]
            return ((NOVEL_DIR.rstrip("/") in command or skill_path + "scripts/" in command)
                    and bool(re.search(r"""workflow[.]py["']?\s+(split|merge|deliver)\b""", command)))
        return False

    def track_delivery(self, name, args, message, payload, error):
        if self._starts_novel_delivery(name, args):
            self.pending_files.update(NOVEL_FILES)
        if name == "publish_sandbox_files" and not error:
            record = {"tool_name": name, "result": getattr(message, "artifact", None) or payload}
            files = file_artifacts_from_tool_trace({"role": "tool_callback", "content": [record]})
            names = [str(item["metadata"]["file_name"]).lower() for item in files]
            confirmed = {n.rsplit(".", 1)[1] for n in names if "." in n}
            # Require both distinct appendices and the generated PDF in a single receipt.
            if NOVEL_FILES & self.pending_files:
                confirmed.update(n for n in names if n in NOVEL_FILES)
                if any(n.endswith(NOVEL_PDF_SUFFIX) for n in names):
                    confirmed.add(NOVEL_PDF_SUFFIX)
            if self.pending_files <= confirmed:
                self.pending_files.clear()
            return

        for directory, (skill_path, extensions) in self.deliveries.items():
            if directory == NOVEL_DIR:
                continue
            if name in {"write_file", "edit_file", "batch_edit_file"}:
                started = str(args.get("file_path", "")).startswith(directory)
            elif name == "execute":
                command = str(args.get("command", ""))
                started = directory in command or skill_path + "scripts/" in command
            elif name == "write_todos" and not error:
                # A declared export can precede the first file write. Completed
                # steps stay in later snapshots after a successful publication.
                steps = [str(t.get("content", "")).lower() for t in args.get("todos", [])
                         if isinstance(t, dict) and t.get("status") in {"pending", "in_progress"}]
                started = any(re.search(r"渲染|交付|发布|导出|生成|publish|render|export", step)
                              and any(ext in step for ext in extensions) for step in steps)
            else:
                continue
            if started:
                self.pending_files.update(extensions)

    def observe(self, call, result):
        name = call["name"]
        message = result
        update = getattr(result, "update", None)
        if isinstance(update, dict) and update.get("messages"):
            message = update["messages"][-1]
        content = getattr(message, "content", None)
        if name == "execute" and isinstance(message, ToolMessage) and isinstance(content, str):
            failure = r"(?m)^\[Command failed with exit code -?[1-9]\d*\]"
            # A trailing shell pipeline can hide the workflow exit status.
            workflow_failed = (self.novel and "workflow.py" in call["args"].get("command", "")
                               and re.search(r"(?m)^\[FAIL\] ", content))
            if (workflow_failed or re.search(failure + r"(?:\n\[Output was truncated due to size limits\])?\s*\Z", content)
                    or content.startswith("Tool result too large,") and re.search(failure, content)):
                message.status = "error"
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
            if self.novel and name in {"execute", "write_file", "edit_file", "batch_edit_file"}:
                command = call["args"].get("command", "")
                if (not error and name == "execute" and isinstance(content, str)
                        and re.search(r"(?:overview|adaptation|analysis|public_opinion)\.json", command)
                        and re.search(r"json\.dump\(|write_text\(|\.write\(", command)):
                    edit = (digest(call["args"]), signature)
                    self.novel_edit_count = self.novel_edit_count + 1 if self.novel_edit == edit else 1
                    self.novel_edit = edit
                else:
                    self.novel_edit_count = 0
                    self.novel_edit = None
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
            if name in {"write_file", "edit_file", "batch_edit_file"} and not error:
                path = call["args"].get("file_path")
                if isinstance(path, str):
                    self.saved.add(path)
            if self.deliveries:
                self.track_delivery(name, call["args"], message, payload, error)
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


class FormatErrors:
    def __init__(self, settings=Settings):
        self.limit = getattr(settings, "max_consecutive_format_errors", Settings.max_consecutive_format_errors)
        self.total_limit = getattr(settings, "max_total_format_errors", Settings.max_total_format_errors)
        self.consecutive = self.total = 0

    def correction(self, response, guard):
        for message in response.result:
            if not isinstance(message, AIMessage):
                continue
            error = _format_error(message)
            if not error:
                continue
            kind, failure, prompt = error
            self.consecutive += 1
            self.total += 1
            stop = (self.consecutive > self.limit or self.total > self.total_limit
                    or bool(guard and (guard.reason or guard.fraction() >= 1)))
            logger.warning(
                "Tool format error run_id=%s child=%s kind=%s consecutive=%d total=%d "
                "stop=%s text_length=%d calls=%d invalid_calls=%d dsml_offset=%d",
                guard.run_id if guard else None, bool(guard and guard.child), kind,
                self.consecutive, self.total, stop, len(message.text), len(message.tool_calls),
                len(message.invalid_tool_calls), dsml_offset(message.text),
            )
            if stop:
                raise AppError(ErrorCode.MODEL_PROVIDER_FAILED, failure, retryable=True)
            if kind == "dsml" and guard and guard.novel:
                prompt += ("本次只提交一个原生工具调用。保留已验证的分块和草稿，"
                           "按最近一次校验错误继续，已通过的简介无需改写。"
                           "修改 JSON 只提交 edit_file，禁止重复内联脚本。")
            return prompt
        self.consecutive = 0
        return guard.retry_delivery(response) if guard else None


def _format_error(message):
    # Reject the entire batch, including any native calls mixed with leaked DSML.
    if dsml_offset(message.text) >= 0:
        return ("dsml", "模型工具指令格式异常，未能继续执行",
                "上次工具指令被当作正文，整批未执行。请通过原生 tool_calls 重新调用所需工具，禁止在正文输出 DSML 或 XML 工具标签。")
    if message.invalid_tool_calls:
        return ("invalid_arguments", "模型工具参数仍无效，本批工具未执行，请重试",
                "上次工具参数不是有效 JSON，整批未执行。请通过原生 tool_calls 重新提交完整调用，"
                "核对对象与数组的闭合、字段层级和字符串转义。工具成功前不得标记任务完成。")
    for index, call in enumerate(message.tool_calls):
        name = call.get("name")
        if name == "batch_edit_file":
            return ("internal_tool", "模型调用了内部工具", "请仅使用 edit_file 提交编辑，系统会自动合并。")
        if not isinstance(name, str) or not name.strip():
            return ("missing_name", "模型缺少工具名称，本批工具未执行，请重试",
                    "上次工具名称为空，整批未执行。请通过原生 tool_calls 重新提交完整调用，填写工具名称、ID 和参数。")
        key = call.get("id")
        if not isinstance(key, str) or not key.strip():
            logger.warning("Missing tool ID: index=%d", index)
            call["id"] = f"call_{uuid4().hex}"
    return None


class ExecutionMiddleware(AgentMiddleware):
    def __init__(self, *, bound_stream=False):
        self.bound_stream = bound_stream

    @staticmethod
    def _prepare_edits(request):
        # The internal tool is registered with ToolNode only. The provider keeps
        # using edit_file and never needs to learn a second editing schema.
        tools = getattr(request, "tools", None) or []
        visible = [t for t in tools if getattr(t, "name", None) != "batch_edit_file"]
        if len(visible) == len(tools):
            return request, False
        return request.override(tools=visible), True

    def wrap_model_call(self, request, handler):
        guard = current_guard.get()
        prepared = guard.prepare(request) if guard else request
        prepared, batch = self._prepare_edits(prepared)
        base = prepared
        errors = guard.format_errors if guard else FormatErrors()
        while True:
            check_cancelled()
            response = invoke_with_retry(handler, prepared)
            if guard:
                response = guard.finish_model(response)
            correction = errors.correction(response, guard)
            if not correction:
                if batch:
                    from app.sandbox.batch_edit import merge_edits
                    return merge_edits(response)
                return response
            prepared = retry_request(base, correction)

    async def awrap_model_call(self, request, handler):
        guard = current_guard.get()
        prepared = await asyncio.to_thread(guard.prepare, request) if guard else request
        prepared, batch = self._prepare_edits(prepared)
        base = prepared
        errors = guard.format_errors if guard else FormatErrors()
        while True:
            check_cancelled()
            response = await ainvoke_with_retry(handler, prepared, bound_stream=self.bound_stream)
            if guard:
                response = await asyncio.to_thread(guard.finish_model, response)
            correction = errors.correction(response, guard)
            if not correction:
                if batch:
                    from app.sandbox.batch_edit import merge_edits
                    return merge_edits(response)
                return response
            prepared = retry_request(base, correction)

    def wrap_tool_call(self, request, handler):
        guard = current_guard.get()
        if guard is None:
            return handler(request)
        call = request.tool_call
        reason = guard.admit(call)
        if reason:
            return guard.blocked(call, reason)
        return guard.observe(call, handler(checked_script_request(request, guard)))

    async def awrap_tool_call(self, request, handler):
        guard = current_guard.get()
        if guard is None:
            return await handler(request)
        call = request.tool_call
        reason = await asyncio.to_thread(guard.admit, call)
        if reason:
            return guard.blocked(call, reason)
        return guard.observe(call, await handler(checked_script_request(request, guard)))
