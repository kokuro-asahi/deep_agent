"""Package moves, independent imports and opt-in execution boundaries."""

import asyncio
from concurrent.futures import ThreadPoolExecutor, TimeoutError
import json
from pathlib import Path
import shutil
from types import SimpleNamespace

import pytest

from app.skill_tools import SkillToolRegistry, _load_module
from app.skills import SkillRegistry
from app.sandbox.backend import selected_skills_backend
from sandbox_helpers import sandbox


ROOT = Path(__file__).resolve().parents[1]


def config(root):
    return SimpleNamespace(agent_filesystem_root=str(root), agent_skills_paths=("skills",))


def package(root, name, source):
    directory = root / "skills" / name
    (directory / "scripts").mkdir(parents=True)
    (directory / "SKILL.md").write_text(f"---\nname: {name}\ndescription: Test package.\n---\n")
    (directory / "scripts/tools.py").write_text(source)
    return directory


def test_loading_one_package_never_imports_an_unselected_adapter(tmp_path):
    package(tmp_path, "hidden", "raise AssertionError('Unselected adapter was imported')")
    package(tmp_path, "selected", "def get_tools():\n    return []\n")
    registry = SkillToolRegistry(config(tmp_path))
    assert registry.tools_for(()) == []
    assert registry.tools_for(("selected",)) == []
    _, files = selected_skills_backend(config(tmp_path), ("selected",))
    assert all(name.startswith("/skills/selected/") for name, _ in files)


def test_helpers_with_identical_names_remain_in_their_own_packages(tmp_path):
    for name in ("first", "second"):
        directory = package(tmp_path, name,
            "from .schema import VALUE\n"
            "def identify():\n    return VALUE\n"
            "def get_tools():\n    return [identify]\n")
        (directory / "scripts/schema.py").write_text(f"VALUE = {name!r}\n")
    registry = SkillToolRegistry(config(tmp_path))
    first, = registry.tools_for(("first",))
    second, = registry.tools_for(("second",))
    assert first() == "first" and second() == "second"
    with pytest.raises(RuntimeError, match="Duplicate skill tool name"):
        registry.tools_for(("first", "second"))


def test_audit_package_can_move_and_change_id_without_backend_changes(sandbox, tmp_path, monkeypatch):
    pytest.importorskip("reportlab")
    pytest.importorskip("pypdf")
    from app.runtime import runtime

    target = tmp_path / "skills" / "renamed-audit"
    shutil.copytree(ROOT / "skills/input-lab-audit", target)
    entry = target / "SKILL.md"
    entry.write_text(entry.read_text().replace("name: input-lab-audit", "name: renamed-audit", 1))
    sandbox.config.agent_filesystem_root = str(tmp_path)
    monkeypatch.setattr(runtime, "get_sandbox_manager", lambda: sandbox.manager)
    monkeypatch.setattr("app.structured_files.execution_scope",
                        lambda: dict(user_id="alice", thread_id="chat", run_id="rename-run"))
    tool, = SkillToolRegistry(sandbox.config).tools_for(("renamed-audit",))
    data = json.loads((target / "examples/report-data.json").read_text())
    result = tool(data)
    assert result["status"] == "succeeded", result
    handle = next(iter(sandbox.provider.handles.values()))
    assert (handle.skills_directory / "renamed-audit/scripts/render_report.py").is_file()
    assert not (handle.skills_directory / "input-lab-audit").exists()
    assert (handle.directory / result["path"].removeprefix("/workspace/")).is_file()


@pytest.mark.parametrize("name", ["../outside.json", "/outside.json", "scripts/../outside.json", "SKILL.md"])
def test_runtime_files_cannot_escape_or_replace_the_package(tmp_path, name):
    package(tmp_path, "selected",
        "def get_tools():\n    return []\n"
        f"def get_runtime_files(context):\n    return {{{name!r}: b'override'}}\n")
    with pytest.raises(ValueError, match="relative paths|conflicts"):
        selected_skills_backend(config(tmp_path), ("selected",))


def test_runtime_files_count_towards_the_package_upload_budget(tmp_path):
    package(tmp_path, "selected",
        "def get_tools():\n    return []\n"
        "def get_runtime_files(context):\n    return {'runtime.json': b'x' * 1024}\n")
    settings = config(tmp_path)
    settings.sandbox_skills_max_bytes = 1024
    with pytest.raises(ValueError, match="SANDBOX_SKILLS_MAX_BYTES"):
        selected_skills_backend(settings, ("selected",))


def test_child_graph_does_not_load_parent_skill_tools(monkeypatch):
    from app.runtime import AgentRuntime
    from test_subagents import settings, ToolModel
    from langchain_core.messages import AIMessage

    runtime = AgentRuntime(settings())
    monkeypatch.setattr(runtime, "create_model", lambda: ToolModel(responses=[AIMessage(content="完成")]))
    selected = []

    def load_tools(skills):
        selected.append(skills)
        assert skills == ()
        return []

    monkeypatch.setattr("app.runtime.get_agent_tools", load_tools)
    assert runtime.deep_agent_kwargs(active_skill_ids=("parent-only",), child=True)["tools"] == []
    assert selected == [()]


def test_child_capabilities_require_the_selected_packages_explicit_hook():
    registry = SkillToolRegistry(config(ROOT))
    assert registry.subagent_tools_for(("input-lab-audit", "input-lab-story-scoring", "ppt-generation"),
                                       "reviewer") == []
    assert registry.subagent_tools_for((), "reviewer") == []
    tools = registry.subagent_tools_for(("enterprise-policy",), "reviewer")
    assert [tool.__name__ for tool in tools] == ["search_enterprise_policy"]


@pytest.mark.parametrize("child", [False, True])
def test_local_skill_files_stay_readonly_for_main_and_child_agents(tmp_path, monkeypatch, child):
    from app.runtime import AgentRuntime
    from langchain_core.language_models.fake_chat_models import FakeListChatModel

    directory = package(tmp_path, "selected", "def get_tools():\n    return []\n")
    target = directory / "SKILL.md"
    original = target.read_bytes()
    runtime = AgentRuntime(config(tmp_path))
    monkeypatch.setattr(runtime, "create_model", lambda: FakeListChatModel(responses=["test"]))
    monkeypatch.setattr("app.runtime.get_agent_tools", lambda skills: [])
    backend = runtime.deep_agent_kwargs(["/skills/selected/"], ("selected",), child=child)["backend"]
    path = "/skills/selected/SKILL.md"
    assert backend.read(path).error is None
    assert backend.download_files([path])[0].content == original
    assert backend.edit(path, "Test package.", "Changed").error
    assert backend.write("/skills/selected/new.py", "changed").error
    assert backend.delete(path).error
    assert backend.upload_files([(path, b"changed")])[0].error

    async def attempt_async_writes():
        assert (await backend.aedit(path, "Test package.", "Changed")).error
        assert (await backend.awrite("/skills/selected/new.py", "changed")).error
        assert (await backend.adelete(path)).error
        assert (await backend.aupload_files([(path, b"changed")]))[0].error

    asyncio.run(attempt_async_writes())
    assert target.read_bytes() == original
    assert not (directory / "new.py").exists()


@pytest.mark.parametrize("invalid", [
    b"missing frontmatter",
    b"---\nname: missing-end\n",
    b"---\nname: [\n---\n",
    b"---\n- not-a-mapping\n---\n",
    b"---\nname: broken\ndescription: Bad metadata.\nmetadata: []\n---\n",
    b"---\nname: broken\n---\n",
    b"\xff\xfe",
])
def test_invalid_unselected_package_does_not_block_valid_skills(tmp_path, invalid, caplog):
    package(tmp_path, "selected", "def get_tools():\n    return []\n")
    broken = package(tmp_path, "broken", "raise AssertionError('Must not load')")
    (broken / "SKILL.md").write_bytes(invalid)
    settings = config(tmp_path)
    registry = SkillRegistry(settings)
    assert [skill.id for skill in registry.list()] == ["selected"]
    assert registry.paths_for(["selected"]) == ["/skills/selected/"]
    assert SkillToolRegistry(settings).tools_for(()) == []
    assert SkillToolRegistry(settings).tools_for(("selected",)) == []
    assert SkillToolRegistry(settings).subagent_tools_for(("selected",), "reviewer") == []
    _, files = selected_skills_backend(settings, ("selected",))
    assert all(name.startswith("/skills/selected/") for name, _ in files)
    with pytest.raises(ValueError, match="Unknown active_skill_ids"):
        registry.paths_for(["broken"])
    with pytest.raises(ValueError, match="Unknown active skill id"):
        SkillToolRegistry(settings).tools_for(("broken",))
    assert "Skipping invalid skill package" in caplog.text


def test_duplicate_ids_disable_only_conflicting_packages(tmp_path, caplog):
    package(tmp_path, "selected", "def get_tools():\n    return []\n")
    for name in ("first", "second", "third"):
        directory = package(tmp_path, name, "raise AssertionError('Must not load')")
        target = directory / "SKILL.md"
        target.write_text(target.read_text().replace(f"name: {name}", "name: conflicting"))
    settings = config(tmp_path)
    assert [skill.id for skill in SkillRegistry(settings).list()] == ["selected"]
    assert SkillToolRegistry(settings).tools_for(("selected",)) == []
    with pytest.raises(ValueError, match="Unknown active skill id: conflicting"):
        SkillToolRegistry(settings).tools_for(("conflicting",))
    assert "Disabling duplicate skill id conflicting" in caplog.text


def test_concurrent_tool_import_waits_for_complete_initialization(tmp_path):
    directory = package(tmp_path, "parallel",
        "from . import control\n"
        "control.loads += 1\n"
        "control.started.set()\n"
        "if not control.release.wait(5):\n    raise RuntimeError('Test import timed out')\n"
        "def identify():\n    return 'ready'\n"
        "def get_tools():\n    return [identify]\n")
    helper = directory / "scripts/control.py"
    helper.write_text("from threading import Event\nstarted = Event()\nrelease = Event()\nloads = 0\n")
    control = _load_module(helper)
    registry = SkillToolRegistry(config(tmp_path))
    from threading import Event
    second_started = Event()

    def second_load():
        second_started.set()
        return registry.tools_for(("parallel",))

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(registry.tools_for, ("parallel",))
        try:
            assert control.started.wait(3)
            second = pool.submit(second_load)
            assert second_started.wait(3)
            with pytest.raises(TimeoutError):
                second.result(timeout=0.1)
        finally:
            control.release.set()
        first_tool, = first.result(timeout=3)
        second_tool, = second.result(timeout=3)
    assert first_tool is second_tool and first_tool() == "ready"
    assert control.loads == 1


def test_failed_tool_import_can_be_retried_without_partial_module(tmp_path):
    directory = package(tmp_path, "retry",
        "from . import control\n"
        "if control.fail:\n    raise RuntimeError('Import failed')\n"
        "def get_tools():\n    return []\n")
    helper = directory / "scripts/control.py"
    helper.write_text("fail = True\n")
    control = _load_module(helper)
    registry = SkillToolRegistry(config(tmp_path))
    with pytest.raises(RuntimeError, match="Import failed"):
        registry.tools_for(("retry",))
    control.fail = False
    assert registry.tools_for(("retry",)) == []
