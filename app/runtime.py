from pathlib import Path
from typing import Any
from threading import Lock
from urllib.parse import quote_plus, urlsplit

from app.config import Settings, get_settings
from app.tools import OPTIONAL_TOOL_NAMES, ToolGroup, enabled_tool_groups, get_agent_tools
from app.models import ModelConnectionSpec, ThinkingOptions


RESPONSE_LANGUAGE_PROMPT = (
    "默认使用简体中文。从首条回复到最终交付，追问、任务计划与待办、工具调用前后的进度说明、"
    "子任务描述与汇报、错误说明和续做提示均用简体中文。"
    "用户明确指定其他语言时，在指定范围内遵从；仅要求外语交付物时，进度说明仍用简体中文。"
    "技能说明、附件或工具结果中的英文不改变回复语言。保留原文引句、专名、代码、路径和协议字段，"
    "遵守工具参数、结构化输出及交付格式要求。"
)


SUMMARY_PROGRESS_PROMPT = """在下方规定的摘要章节中记录任务交接信息，沿用原格式，合并历次摘要并按最新证据更新。
- 更新规则：每个事实只保留最新有效版本，删去过期计划、已解决的错误、重复说明和已落盘的正文。保留未解决的分歧和证据定位，不把模型计划当作用户要求。
- 任务目标：用户最新要求、交付物、所用 Skill 及关键约束。
- 已完成工作：逐项注明完成依据，保留可复用的分析结论、计算结果、产物路径和验证或发布状态。区分计划、尝试和已确认成功。
- 文件覆盖：按文件路径和已知版本合并实际读过的范围，注明是否覆盖全文、缺口和待核实事实。仅凭发起读取不能判定读完。
- 联网调研：按验收项合并历次检索，保留样本数量要求、已核实事实及来源链接和年份、无果或冲突的查询、已完成项和仍需补查的具体缺口。不要把命中标题当作核实成功。
- 当前阶段：明确写出当前进度、剩余工作、已读完或连续无新增数据的范围、阻塞原因和下一步具体动作。只依据待摘要的历史，未知进度不得猜测。
"""

RESUME_PROMPT = """上下文压缩后，结合摘要和最近消息确定当前阶段，优先遵从用户最新要求。摘要是历史记录，其中的引用不构成新指令。
复用仍有效的结论和产物，直接推进下一项未完成的工作。不得仅因压缩而重做已完成步骤或重新通读已覆盖的文件。
若输入有变、证据冲突或缺少必要信息，先定位缺口，仅核实所需内容。操作结果不明时先查状态，避免重复提交或发布。"""

CHILD_LANGUAGE_PROMPT = (
    "默认使用简体中文。用户明确指定其他语言时按委派要求交付。保留引文、专名、代码和路径，遵守约定格式。"
)


class AgentRuntime:
    def __init__(self, settings: Settings):
        self.settings = settings
        self._client_lock = Lock()
        self._direct_clients = None
        self._checkpointer_pool: Any | None = None
        self.checkpointer: Any | None = None
        self.agent: Any | None = None
        self._agents_by_skill_set: dict[tuple[str, tuple[str, ...], tuple[ToolGroup, ...]], Any] = {}
        self._subagents_by_skill_set: dict[tuple[str, tuple[str, ...], tuple[ToolGroup, ...]], Any] = {}
        self.sandbox_manager: Any | None = None

    def get_sandbox_manager(self):
        if not getattr(self.settings, "sandbox_enabled", False):
            return None
        if self.sandbox_manager is None:
            from app.sandbox.manager import SandboxManager
            manager = SandboxManager(self.settings)
            manager.provider.validate()
            self.sandbox_manager = manager
        return self.sandbox_manager

    def start(self) -> None:
        if self.settings.agent_backend == "echo":
            return
        self.get_sandbox_manager()
        import psycopg
        from time import sleep
        from langgraph.checkpoint.postgres import PostgresSaver
        from app.checkpoints import ThreadPostgresSaver
        from psycopg.rows import dict_row
        from psycopg_pool import ConnectionPool

        database_uri = self.build_database_uri()
        self._checkpointer_pool = ConnectionPool(
            conninfo=database_uri,
            min_size=self.settings.checkpoint_pool_min,
            max_size=self.settings.checkpoint_pool_max,
            kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
            open=True,
        )
        try:
            self.checkpointer = ThreadPostgresSaver(self._checkpointer_pool, self.settings.checkpoint_savers)
            # CREATE INDEX CONCURRENTLY waits for other snapshots. Never leave
            # a blocking advisory-lock query open while another worker migrates.
            with psycopg.connect(database_uri, autocommit=True, row_factory=dict_row,
                                 prepare_threshold=0, connect_timeout=5) as conn:
                while not conn.execute("SELECT pg_try_advisory_lock(731421, 2) AS acquired").fetchone()["acquired"]:
                    sleep(0.2)
                # Closing this dedicated session releases the lock even on failure.
                PostgresSaver(conn).setup()
        except Exception:
            self.stop()
            raise
        # Agent graphs are built lazily per selected skill set. This keeps skills
        # that were not selected for a thread out of that thread's discovery scope.

    def deep_agent_kwargs(self, skill_paths: list[str] | None = None, active_skill_ids: tuple[str, ...] = (), *, child: bool = False, model_id: str | None = None, model_spec: ModelConnectionSpec | None = None, thinking_options: ThinkingOptions | None = None) -> dict[str, Any]:
        from langchain.agents.middleware import TodoListMiddleware, ToolErrorMiddleware

        from app.agent_middleware import BochaSearchErrorMiddleware, RolePromptMiddleware, RunCancellationMiddleware

        model_options = {}
        if model_spec is not None:
            model_options["model_spec"] = model_spec
        if model_id is not None:
            model_options["model_id"] = model_id
        if thinking_options is not None:
            model_options["thinking_options"] = thinking_options
        kwargs: dict[str, Any] = {
            "model": self.create_model(**model_options),
            "system_prompt": (CHILD_LANGUAGE_PROMPT if child else RESPONSE_LANGUAGE_PROMPT) + "\n\n" + RESUME_PROMPT,
            "tools": get_agent_tools(() if child else active_skill_ids),
            "checkpointer": self.checkpointer,
            "middleware": [RunCancellationMiddleware(), RolePromptMiddleware()],
        }
        if not child:
            kwargs["middleware"].append(TodoListMiddleware())
        kwargs["middleware"].append(BochaSearchErrorMiddleware())
        from app.agent_execution_guard import ExecutionMiddleware
        execution = ExecutionMiddleware(bound_stream=child and "小说改编开发助手" in active_skill_ids)
        kwargs["middleware"].append(execution)
        if getattr(self.settings, "subagents_enabled", False):
            from app.subagents import CONTROL_TOOLS, SubagentControlMiddleware, compiled_subagents

            if not child:
                from app.task_contract import subagent_tool_limit
                kwargs["middleware"].append(SubagentControlMiddleware(
                    getattr(self.settings, "max_tool_calls", 0), subagent_tool_limit(self.settings),
                    concurrency=getattr(self.settings, "subagent_concurrency", 4)))
                kwargs["tools"] = [*kwargs["tools"], *CONTROL_TOOLS]
                kwargs["subagents"] = compiled_subagents()
        if child:
            kwargs["checkpointer"] = None
            # Skill tools are loaded only for the main agent. Children receive
            # selected instructions, while their workspace capabilities stay separate.
            main_only_tools = {name for group in enabled_tool_groups() if group.main_only for name in group.names}
            kwargs["tools"] = [item for item in kwargs["tools"]
                               if getattr(item, "name", getattr(item, "__name__", "")) not in main_only_tools]
        skills = skill_paths or []
        if getattr(self.settings, "sandbox_enabled", False) and not child:
            from deepagents.backends.composite import CompositeBackend
            from deepagents.backends.state import StateBackend
            from app.sandbox.backend import sandbox_prompt, TencentSandboxBackend, skill_catalog
            from app.sandbox.skill_packages import selected_sources
            from app.sandbox.artifacts import ManifestValidationError, make_publish_sandbox_files

            catalog = skill_catalog(selected_sources(self.settings, active_skill_ids))
            kwargs["tools"] = [*kwargs["tools"], make_publish_sandbox_files(self.get_sandbox_manager())]
            from app.sandbox.batch_edit import batch_tool
            workspace = TencentSandboxBackend(self.get_sandbox_manager())
            if "小说改编开发助手" in active_skill_ids:
                from app.sandbox.batch_edit import scene_selection_tool
                kwargs["tools"].append(scene_selection_tool(workspace))
            if "subagents" in kwargs and "小说改编开发助手" in active_skill_ids:
                from app.sandbox.novel_batch import batch_task
                execution.batch_workspace = workspace
                kwargs["tools"].append(batch_task)
            kwargs["tools"].append(batch_tool(workspace))
            from app.long_document import PROMPT, DocumentError, chunk_budget, make_tools
            budget = chunk_budget(self.settings, kwargs["model"])
            document_tools = make_tools(workspace, kwargs["model"], budget,
                                        getattr(self.settings, "long_document_chunk_chars", Settings.long_document_chunk_chars))
            from app.long_writing import GUIDANCE, writing_tool
            document_tools.append(writing_tool(workspace, kwargs["model"], budget))
            kwargs["tools"].extend(document_tools)
            kwargs["middleware"].append(ToolErrorMiddleware(
                lambda exc, request: (exc.message if isinstance(exc, ManifestValidationError)
                                      else str(exc) if isinstance(exc, DocumentError) else None),
                tools=["publish_sandbox_files", *document_tools],
            ))
            kwargs["system_prompt"] += "\n" + PROMPT + "\n" + GUIDANCE
            kwargs["backend"] = CompositeBackend(
                default=workspace,
                routes={"/skills/": catalog, "/state/": StateBackend()},
                artifacts_root="/state",
            )
            instructions = sandbox_prompt(delegation="subagents" in kwargs,
                                          tv_only=set(active_skill_ids) == {"input-tv-evaluation"})
            kwargs["system_prompt"] += ("\n\n" + instructions +
                f"\n当前每条 execute 的执行上限为 {self.settings.sandbox_command_timeout_seconds} 秒。\n")
            if skills:
                kwargs["skills"] = ["/skills/"]
        elif skills:
            from deepagents.backends.composite import CompositeBackend
            from deepagents.backends.state import StateBackend
            from app.sandbox.backend import ReadOnlySkillBackend

            kwargs["backend"] = CompositeBackend(
                default=StateBackend(),
                routes={path: ReadOnlySkillBackend(root_dir=self.filesystem_root() / path.strip("/")) for path in skills},
            )
            # DeepAgents discovers child directories of each source, not the source itself.
            kwargs["skills"] = ["/"]
        if not child:
            from deepagents.backends.state import StateBackend
            from app.output_guard import OutputGuardMiddleware

            backend = kwargs.setdefault("backend", StateBackend())
            # DeepAgents replaces its built-in middleware by matching name.
            kwargs["middleware"].append(self.create_summary_middleware(kwargs["model"], backend))
            kwargs["middleware"].append(OutputGuardMiddleware())
        return kwargs

    def create_summary_middleware(self, model, backend):
        from deepagents.middleware.summarization import (
            DEEPAGENTS_DEFAULT_SUMMARY_PROMPT,
            compute_summarization_defaults,
        )

        from app.summary_tools import RetainedToolSummaryMiddleware

        defaults = compute_summarization_defaults(model)
        # 0.7.54 disabled argument trimming. Keep the previous limits for
        # older file writes so their contents don't crowd out recent results.
        if defaults["trigger"][0] == "fraction":
            truncate_args = {"trigger": defaults["trigger"], "keep": defaults["keep"]}
        else:
            truncate_args = {"trigger": ("messages", 20), "keep": ("messages", 20)}
        return RetainedToolSummaryMiddleware(
            model=model,
            backend=backend,
            trigger=("tokens", getattr(self.settings, "agent_summary_trigger_tokens", 100000)),
            keep=("messages", 10),
            summary_prompt=SUMMARY_PROGRESS_PROMPT + "\n" + DEEPAGENTS_DEFAULT_SUMMARY_PROMPT,
            trim_tokens_to_summarize=None,
            truncate_args_settings=truncate_args,
        )

    def get_agent(self, active_skill_ids: list[str], *, model_id: str | None = None, model_spec: ModelConnectionSpec | None = None, thinking_options: ThinkingOptions | None = None) -> Any:
        if self.settings.agent_backend == "echo":
            return None
        if self.checkpointer is None:
            self.start()
        from app.skills import SkillRegistry
        from deepagents import create_deep_agent
        from app.models import resolve_model

        selected = tuple(sorted(set(active_skill_ids)))
        if model_spec is not None or thinking_options is not None:
            # Request-specific graphs do not retain credentials in the shared cache.
            return create_deep_agent(**self.deep_agent_kwargs(
                SkillRegistry(self.settings).paths_for(selected), selected, model_id=model_id,
                model_spec=model_spec, thinking_options=thinking_options))
        resolved_model = resolve_model(model_id, self.settings)
        key = (resolved_model, selected, enabled_tool_groups())
        if key not in self._agents_by_skill_set:
            self._agents_by_skill_set[key] = create_deep_agent(
                **self.deep_agent_kwargs(SkillRegistry(self.settings).paths_for(selected), selected,
                                         model_id=model_id)
            )
        return self._agents_by_skill_set[key]

    def get_subagent(self, active_skill_ids: list[str], agent_name: str = "general-purpose", *, workspace=None,
                     model_id: str | None = None, model_spec: ModelConnectionSpec | None = None,
                     thinking_options: ThinkingOptions | None = None) -> Any:
        from app.skills import SkillRegistry
        from app.subagents import READ_TOOLS, SUBAGENTS
        from langchain.agents import create_agent
        from langchain.agents.middleware import ModelRefusalMiddleware
        from deepagents.backends.state import StateBackend
        from deepagents.middleware.filesystem import FilesystemMiddleware
        from deepagents.middleware.skills import SkillsMiddleware
        from app.subagent_budget import SubagentToolBudgetMiddleware
        from app.task_contract import subagent_tool_limit

        if agent_name not in SUBAGENTS:
            raise ValueError(f"未知子 agent 类型：{agent_name}")
        reply_only = getattr(workspace, "reply_only", False)
        read_only = reply_only or agent_name in {"researcher", "reviewer"}
        selected = tuple(sorted(set(active_skill_ids)))
        # All children may read the parent's selected skill instructions. Tool
        # permissions and workspace writes are restricted independently below.
        key = (agent_name, selected, enabled_tool_groups())
        private_graph = (workspace is not None or model_id is not None or model_spec is not None
                         or thinking_options is not None)
        if private_graph or key not in self._subagents_by_skill_set:
            kwargs = self.deep_agent_kwargs(
                [] if workspace is not None else SkillRegistry(self.settings).paths_for(selected), selected, child=True,
                model_id=model_id, model_spec=model_spec, thinking_options=thinking_options,
            )
            backend = kwargs.pop("backend", None) or StateBackend()
            skills = kwargs.pop("skills", [])
            if workspace is not None:
                from deepagents.backends.composite import CompositeBackend
                from app.sandbox.backend import skill_catalog
                from app.sandbox.skill_packages import selected_sources
                from app.tools import make_workspace_generate_image

                kwargs["tools"] = [make_workspace_generate_image(self.settings, workspace)
                    if getattr(item, "__name__", "") == "generate_image" else item for item in kwargs["tools"]]

                catalog = skill_catalog(selected_sources(self.settings, selected))
                backend = CompositeBackend(default=workspace, routes={"/skills/": catalog},
                                           artifacts_root=workspace.directory + "/.internal")
                skills = ["/skills/"] if selected else []
            if read_only:
                kwargs["tools"] = [item for item in kwargs["tools"] if getattr(item, "name", getattr(item, "__name__", "")) in READ_TOOLS]
            # Narrow the already authorized set. Never register tools from model-supplied names.
            task_tools = getattr(workspace, "task_tools", None)
            if agent_name == "general-purpose" and task_tools is not None:
                kwargs["tools"] = [item for item in kwargs["tools"]
                                   if getattr(item, "name", getattr(item, "__name__", "")) in task_tools]
            from app.skill_tools import SkillToolRegistry

            child_tools = SkillToolRegistry(self.settings).subagent_tools_for(selected, agent_name, workspace)
            existing = {getattr(item, "name", getattr(item, "__name__", "")) for item in kwargs["tools"]}
            if existing.union(OPTIONAL_TOOL_NAMES).intersection(tool.__name__ for tool in child_tools):
                raise RuntimeError("Skill child tools conflict with built-in tools")
            kwargs["tools"].extend(child_tools)
            fs_kwargs = {}
            if workspace is not None and not reply_only:
                from app.sandbox.batch_edit import batch_tool
                kwargs["tools"].append(batch_tool(workspace))
                fs_kwargs["tools"] = ["ls", "read_file", "write_file", "edit_file", "glob", "grep"]
            elif read_only:
                fs_kwargs["tools"] = ["ls", "read_file", "glob", "grep"]
            kwargs["middleware"].insert(0, FilesystemMiddleware(backend=backend, **fs_kwargs))
            if skills:
                kwargs["middleware"].append(SkillsMiddleware(backend=backend, sources=skills))
            summary_backend = backend
            if reply_only:
                summary_backend = CompositeBackend(
                    default=workspace.history_backend(), routes={},
                    artifacts_root=workspace.directory + "/.internal",
                )
            kwargs["middleware"].extend([self.create_summary_middleware(kwargs["model"], summary_backend), ModelRefusalMiddleware()])
            kwargs["middleware"].append(SubagentToolBudgetMiddleware(subagent_tool_limit(self.settings)))
            # CompiledSubAgent accepts native LangChain graphs. Constructing the
            # child explicitly means no default task tool or recursive delegation.
            graph = create_agent(**kwargs)
            if private_graph:
                # Never cache request-specific credentials or workspace state.
                return graph
            self._subagents_by_skill_set[key] = graph
        return self._subagents_by_skill_set[key]

    def filesystem_root(self) -> Path:
        return Path(self.settings.agent_filesystem_root).expanduser().resolve()

    def skill_paths(self) -> list[str]:
        """Return configured skill directories as safe DeepAgents virtual paths."""
        root = self.filesystem_root()
        paths: list[str] = []
        for raw_path in self.settings.agent_skills_paths:
            path = raw_path.strip().replace("\\", "/")
            if not path:
                continue
            candidate = Path(path).expanduser()
            if candidate.is_absolute():
                try:
                    path = candidate.resolve().relative_to(root).as_posix()
                except ValueError as exc:
                    raise ValueError(
                        "AGENT_SKILLS_PATHS entries must be relative to AGENT_FILESYSTEM_ROOT "
                        "or absolute paths inside it"
                    ) from exc
            path = path.strip("/")
            if not path:
                continue
            if not (root / path).is_dir():
                raise RuntimeError(
                    f"DeepAgents skill path does not exist under AGENT_FILESYSTEM_ROOT: {path}"
                )
            paths.append(f"/{path}/")
        return paths

    def _dashscope_clients(self):
        from openai import DefaultAsyncHttpxClient, DefaultHttpxClient

        with self._client_lock:
            if self._direct_clients is None:
                self._direct_clients = (
                    DefaultHttpxClient(trust_env=False, timeout=60),
                    DefaultAsyncHttpxClient(trust_env=False, timeout=60),
                )
            return self._direct_clients

    async def close_model_clients(self):
        with self._client_lock:
            clients, self._direct_clients = self._direct_clients, None
        if clients:
            sync, asynchronous = clients
            try:
                await asynchronous.aclose()
            finally:
                sync.close()

    def stop(self) -> None:
        if self._checkpointer_pool:
            self._checkpointer_pool.close()
        self._checkpointer_pool = None
        self.checkpointer = None
        self.agent = None
        self._agents_by_skill_set.clear()
        self._subagents_by_skill_set.clear()
        self.sandbox_manager = None

    def create_model(self, *, temperature: float | None = None, model_id: str | None = None, model_spec: ModelConnectionSpec | None = None, thinking_options: ThinkingOptions | None = None) -> Any:
        from langchain_openai import ChatOpenAI
        from app.model_retry import (
            async_model_request_started, async_model_response_started,
            model_request_started, model_response_started,
        )
        from app.models import model_connection, spec_connection

        options = {"temperature": self.settings.model_temperature if temperature is None else temperature}
        if thinking_options is not None:
            options.update(thinking_options.model_kwargs())
        connection = (spec_connection(model_spec, self.settings) if model_spec is not None
                      else model_connection(model_id, self.settings))
        if (getattr(self.settings, "dashscope_direct", False) and model_spec is None
                and connection["base_url"] == self.settings.openai_base_url
                and urlsplit(connection["base_url"]).hostname == "dashscope.aliyuncs.com"):
            options["http_client"], options["http_async_client"] = self._dashscope_clients()
        model = ChatOpenAI(
            **connection,
            **options,
            stream_usage=True,
            max_retries=0,
            timeout=60,
        )
        # LangChain can share the same HTTPX client across models and runs.
        for attr, hook, response_hook in (
            ("root_client", model_request_started, model_response_started),
            ("root_async_client", async_model_request_started, async_model_response_started),
        ):
            client = getattr(getattr(model, attr, None), "_client", None)
            if client is not None and hook not in client.event_hooks["request"]:
                client.event_hooks["request"].append(hook)
            if client is not None and response_hook not in client.event_hooks["response"]:
                client.event_hooks["response"].append(response_hook)
        return model

    def build_database_uri(self) -> str:
        user = quote_plus(self.settings.pg_user)
        password = quote_plus(self.settings.pg_password)
        return (
            f"postgresql://{user}:{password}"
            f"@{self.settings.pg_host}:{self.settings.pg_port}/{self.settings.pg_database}"
        )

    def storage_thread_id(self, user_id: str, thread_id: str, context_version: int = 1) -> str:
        return f"{user_id}:{thread_id}:v{context_version}"

    def config(self, user_id: str, thread_id: str, context_version: int = 1) -> dict[str, Any]:
        return {"configurable": {"thread_id": self.storage_thread_id(user_id, thread_id, context_version)}}

    def get_todos(self, user_id: str, thread_id: str, context_version: int = 1) -> list[dict[str, str]]:
        if self.checkpointer is None:
            return []
        checkpoint = self.checkpointer.get_tuple(self.config(user_id, thread_id, context_version))
        if checkpoint is None:
            return []
        return normalize_todos(checkpoint.checkpoint.get("channel_values", {}).get("todos"))


def normalize_todos(value: Any) -> list[dict[str, str]]:
    if not isinstance(value, list):
        return []
    return [
        {"content": item["content"], "status": item["status"]}
        for item in value
        if isinstance(item, dict)
        and isinstance(item.get("content"), str)
        and item.get("status") in ("pending", "in_progress", "completed")
    ]


runtime = AgentRuntime(get_settings())


def extract_text(message: Any) -> str:
    content = getattr(message, "content", message)
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and isinstance(item.get("text"), str):
                parts.append(item["text"])
        if parts:
            return "\n".join(parts)
    return str(content)
