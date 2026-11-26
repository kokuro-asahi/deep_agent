from pathlib import Path
from typing import Any
from urllib.parse import quote_plus

from app.config import Settings, get_settings
from app.tools import get_agent_tools


class AgentRuntime:
    def __init__(self, settings: Settings):
        self.settings = settings
        self._checkpointer_pool: Any | None = None
        self.checkpointer: Any | None = None
        self.agent: Any | None = None
        self._agents_by_skill_set: dict[tuple[str, ...], Any] = {}
        self._subagents_by_skill_set: dict[tuple[str, ...], Any] = {}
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
        from langgraph.checkpoint.postgres import PostgresSaver
        from psycopg.rows import dict_row
        from psycopg_pool import ConnectionPool

        database_uri = self.build_database_uri()
        self._checkpointer_pool = ConnectionPool(
            conninfo=database_uri,
            kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
            open=True,
        )
        self.checkpointer = PostgresSaver(self._checkpointer_pool)
        self.checkpointer.setup()
        # Agent graphs are built lazily per selected skill set. This keeps skills
        # that were not selected for a thread out of that thread's discovery scope.

    def deep_agent_kwargs(self, skill_paths: list[str] | None = None, active_skill_ids: tuple[str, ...] = (), *, child: bool = False) -> dict[str, Any]:
        from langchain.agents.middleware import TodoListMiddleware

        from app.agent_middleware import RolePromptMiddleware

        kwargs: dict[str, Any] = {
            "model": self.create_model(),
            "tools": get_agent_tools(active_skill_ids),
            "checkpointer": self.checkpointer,
            "middleware": [RolePromptMiddleware(), TodoListMiddleware()],
        }
        if getattr(self.settings, "subagents_enabled", False):
            from app.subagents import CONTROL_TOOLS, SubagentControlMiddleware, compiled_subagents

            if not child:
                kwargs["middleware"].append(SubagentControlMiddleware())
                kwargs["tools"] = [*kwargs["tools"], *CONTROL_TOOLS]
                kwargs["subagents"] = compiled_subagents()
        if child:
            kwargs["checkpointer"] = None
            # Video jobs and uploaded media belong to the authenticated main
            # conversation; isolated child workspaces cannot submit these jobs.
            video_tools = {"submit_image_video", "submit_audio_video", "get_video_status", "download_video"}
            kwargs["tools"] = [item for item in kwargs["tools"]
                               if getattr(item, "name", getattr(item, "__name__", "")) not in video_tools]
        skills = skill_paths or []
        if getattr(self.settings, "sandbox_enabled", False) and not child:
            from deepagents.backends.composite import CompositeBackend
            from deepagents.backends.state import StateBackend
            from app.sandbox.backend import SANDBOX_PROMPT, TencentSandboxBackend, selected_skills_backend
            from app.sandbox.artifacts import make_publish_sandbox_files

            catalog, skill_files = selected_skills_backend(self.settings, active_skill_ids)
            kwargs["tools"] = [*kwargs["tools"], make_publish_sandbox_files(self.get_sandbox_manager(), skill_files)]
            kwargs["backend"] = CompositeBackend(
                default=TencentSandboxBackend(self.get_sandbox_manager(), skill_files),
                routes={"/skills/": catalog, "/state/": StateBackend()},
                artifacts_root="/state",
            )
            kwargs["system_prompt"] = SANDBOX_PROMPT
            if skills:
                kwargs["skills"] = ["/skills/"]
        elif skills:
            from deepagents.backends.composite import CompositeBackend
            from deepagents.backends.filesystem import FilesystemBackend
            from deepagents.backends.state import StateBackend

            kwargs["backend"] = CompositeBackend(
                default=StateBackend(),
                routes={path: FilesystemBackend(root_dir=self.filesystem_root() / path.strip("/")) for path in skills},
            )
            # DeepAgents discovers child directories of each source, not the source itself.
            kwargs["skills"] = ["/"]
        if not child:
            from deepagents.backends.state import StateBackend

            backend = kwargs.setdefault("backend", StateBackend())
            # DeepAgents replaces its built-in middleware by matching name.
            kwargs["middleware"].append(self.create_summary_middleware(kwargs["model"], backend))
        return kwargs

    def create_summary_middleware(self, model, backend):
        from deepagents.middleware.summarization import (
            DEEPAGENTS_DEFAULT_SUMMARY_PROMPT,
            SummarizationMiddleware,
            compute_summarization_defaults,
        )

        defaults = compute_summarization_defaults(model)
        return SummarizationMiddleware(
            model=model,
            backend=backend,
            trigger=("tokens", getattr(self.settings, "agent_summary_trigger_tokens", 100000)),
            keep=("messages", 6),
            summary_prompt=DEEPAGENTS_DEFAULT_SUMMARY_PROMPT,
            trim_tokens_to_summarize=None,
            truncate_args_settings=defaults["truncate_args_settings"],
        )

    def get_agent(self, active_skill_ids: list[str]) -> Any:
        if self.settings.agent_backend == "echo":
            return None
        if self.checkpointer is None:
            self.start()
        from app.skills import SkillRegistry
        from deepagents import create_deep_agent

        key = tuple(sorted(set(active_skill_ids)))
        if key not in self._agents_by_skill_set:
            self._agents_by_skill_set[key] = create_deep_agent(
                **self.deep_agent_kwargs(SkillRegistry(self.settings).paths_for(key), key)
            )
        return self._agents_by_skill_set[key]

    def get_subagent(self, active_skill_ids: list[str], agent_name: str = "general-purpose", *, workspace=None) -> Any:
        from app.skills import SkillRegistry
        from app.subagents import READ_TOOLS, SUBAGENTS
        from langchain.agents import create_agent
        from langchain.agents.middleware import ModelRefusalMiddleware
        from deepagents.backends.state import StateBackend
        from deepagents.middleware.filesystem import FilesystemMiddleware
        from deepagents.middleware.skills import SkillsMiddleware

        if agent_name not in SUBAGENTS:
            raise ValueError(f"未知子 agent 类型：{agent_name}")
        read_only = agent_name in {"researcher", "reviewer"}
        selected = tuple(sorted(set(active_skill_ids)))
        if read_only:
            selected = tuple(skill for skill in selected if skill == "enterprise-policy")
        key = (agent_name, *selected)
        if workspace is not None or key not in self._subagents_by_skill_set:
            kwargs = self.deep_agent_kwargs(
                [] if workspace is not None else SkillRegistry(self.settings).paths_for(selected), selected, child=True,
            )
            backend = kwargs.pop("backend", None) or StateBackend()
            skills = kwargs.pop("skills", [])
            if workspace is not None:
                from deepagents.backends.composite import CompositeBackend
                from app.sandbox.backend import selected_skills_backend
                from app.tools import make_workspace_generate_image

                kwargs["tools"] = [make_workspace_generate_image(self.settings, workspace)
                    if getattr(item, "__name__", "") == "generate_image" else item for item in kwargs["tools"]]

                catalog, _ = selected_skills_backend(self.settings, selected)
                backend = CompositeBackend(default=workspace, routes={"/skills/": catalog},
                                           artifacts_root=workspace.directory + "/.internal")
                skills = ["/skills/"] if selected else []
            if read_only:
                kwargs["tools"] = [item for item in kwargs["tools"] if getattr(item, "name", getattr(item, "__name__", "")) in READ_TOOLS]
            fs_kwargs = {}
            if workspace is not None:
                fs_kwargs["tools"] = ["ls", "read_file", "write_file", "edit_file", "glob", "grep"]
            elif read_only:
                fs_kwargs["tools"] = ["ls", "read_file", "glob", "grep"]
            kwargs["middleware"].insert(0, FilesystemMiddleware(backend=backend, **fs_kwargs))
            if skills:
                kwargs["middleware"].append(SkillsMiddleware(backend=backend, sources=skills))
            kwargs["middleware"].extend([self.create_summary_middleware(kwargs["model"], backend), ModelRefusalMiddleware()])
            # CompiledSubAgent accepts native LangChain graphs. Constructing the
            # child explicitly means no default task tool or recursive delegation.
            graph = create_agent(**kwargs)
            if workspace is not None:
                # Task identity and output directory must never leak through
                # the skill-set graph cache into another task or user.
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

    def stop(self) -> None:
        if self._checkpointer_pool:
            self._checkpointer_pool.close()
        self._checkpointer_pool = None
        self.checkpointer = None
        self.agent = None
        self._agents_by_skill_set.clear()
        self._subagents_by_skill_set.clear()
        self.sandbox_manager = None

    def create_model(self, *, temperature: float = 0.2) -> Any:
        from langchain_openai import ChatOpenAI

        if not self.settings.openai_api_key:
            raise RuntimeError("缺少 DASHSCOPE_API_KEY 或 OPENAI_API_KEY")
        if not self.settings.openai_base_url:
            raise RuntimeError("缺少 BASE_URL 或 OPENAI_BASE_URL")
        return ChatOpenAI(
            model=self.settings.agent_model,
            api_key=self.settings.openai_api_key,
            base_url=self.settings.openai_base_url,
            temperature=temperature,
            stream_usage=True,
            max_retries=2,
            timeout=60,
        )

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
