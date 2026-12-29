"""Load opt-in tool entrypoints supplied by local skills."""

from __future__ import annotations

import hashlib
import importlib
import sys
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from importlib.machinery import ModuleSpec
from pathlib import Path
from threading import Lock
from types import ModuleType

from app.config import Settings, get_settings
from app.skills import SkillDefinition, SkillRegistry


_package_lock = Lock()


@dataclass(frozen=True)
class SkillContext:
    """Bind an adapter to the discovered package, never to a copied skill ID."""

    settings: Settings
    definition: SkillDefinition

    def render(self, directory, payload, *, report_name=None, bundle=False, renderer="render_report.py",
               arguments=("{input}", "{output}")):
        from app.structured_files import render_structured_file

        return render_structured_file(self.definition.id, directory, payload,
                                      report_name=report_name, bundle=bundle, renderer=renderer, arguments=arguments)


class SkillToolRegistry:
    """Discover ``scripts/tools.py`` entrypoints for enabled skills only."""

    def __init__(self, settings: Settings):
        self.settings = settings

    def tools_for(self, active_skill_ids: tuple[str, ...] = ()) -> list[Callable[..., object]]:
        available = {skill.id: skill for skill in SkillRegistry(self.settings).list()}
        tools: list[Callable[..., object]] = []
        seen_names: set[str] = set()
        root = Path(self.settings.agent_filesystem_root).expanduser().resolve()

        for skill_id in active_skill_ids:
            skill = available.get(skill_id)
            if skill is None:
                raise ValueError(f"Unknown active skill id: {skill_id}")
            entrypoint = root / skill.path.strip("/") / "scripts" / "tools.py"
            if not entrypoint.is_file():
                continue
            context = SkillContext(self.settings, skill)
            for tool in _tools_from_module(_load_module(entrypoint), context):
                if tool.__name__ in seen_names:
                    raise RuntimeError(f"Duplicate skill tool name: {tool.__name__}")
                seen_names.add(tool.__name__)
                tools.append(tool)
        return tools

    def runtime_files_for(self, skill: SkillDefinition) -> dict[str, bytes]:
        """Ask the selected package for its explicitly public sandbox settings."""
        root = Path(self.settings.agent_filesystem_root).expanduser().resolve()
        entrypoint = root / skill.path.strip("/") / "scripts" / "tools.py"
        if not entrypoint.is_file():
            return {}
        factory = getattr(_load_module(entrypoint), "get_runtime_files", None)
        if factory is None:
            return {}
        result = factory(SkillContext(self.settings, skill))
        if not isinstance(result, dict):
            raise ValueError("get_runtime_files() must return a mapping of relative paths to bytes")
        return result

    def subagent_tools_for(self, active_skill_ids, agent_name, workspace=None):
        """Children get only capabilities explicitly supplied by a selected package."""
        definitions = {skill.id: skill for skill in SkillRegistry(self.settings).list()}
        root = Path(self.settings.agent_filesystem_root).expanduser().resolve()
        tools, names = [], set()
        for skill_id in active_skill_ids:
            skill = definitions.get(skill_id)
            if skill is None:
                raise ValueError(f"Unknown active skill id: {skill_id}")
            entrypoint = root / skill.path.strip("/") / "scripts" / "tools.py"
            if not entrypoint.is_file():
                continue
            factory = getattr(_load_module(entrypoint), "get_subagent_tools", None)
            if factory is None:
                continue
            for tool in _validate_tools(factory(SkillContext(self.settings, skill), agent_name, workspace), entrypoint):
                if tool.__name__ in names:
                    raise RuntimeError(f"Duplicate skill tool name: {tool.__name__}")
                names.add(tool.__name__)
                tools.append(tool)
        return tools


def _load_module(entrypoint: Path) -> ModuleType:
    entrypoint = entrypoint.resolve()
    digest = hashlib.sha256(str(entrypoint.parent).encode()).hexdigest()[:16]
    package_name = f"local_skill_tools_{digest}"
    with _package_lock:
        if package_name not in sys.modules:
            package = ModuleType(package_name)
            package.__path__ = [str(entrypoint.parent)]
            package.__package__ = package_name
            package.__spec__ = ModuleSpec(package_name, loader=None, is_package=True)
            sys.modules[package_name] = package
    module_name = f"{package_name}.{entrypoint.stem}"
    # Python's per-module import lock waits for initialization, including
    # relative helper imports, and removes failed imports from sys.modules.
    return importlib.import_module(module_name)


def _tools_from_module(module: ModuleType, context: SkillContext) -> list[Callable[..., object]]:
    bound_factory = getattr(module, "create_tools", None)
    factory = bound_factory or getattr(module, "get_tools", None)
    if not callable(factory):
        raise ValueError(f"Skill tool entrypoint must define create_tools(context) or get_tools(): {module.__file__}")
    result = factory(context) if bound_factory else factory()
    return _validate_tools(result, module.__file__)


def _validate_tools(result, entrypoint):
    if not isinstance(result, Iterable):
        raise ValueError(f"Skill tool factory must return an iterable: {entrypoint}")
    tools = list(result)
    if not all(callable(tool) and getattr(tool, "__name__", "") for tool in tools):
        raise ValueError(f"Skill tool factory must return named callables: {entrypoint}")
    return tools


skill_tool_registry = SkillToolRegistry(get_settings())
