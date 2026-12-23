import asyncio
from pathlib import Path

from fastapi import HTTPException
import pytest

from app.sandbox.backend import skill_catalog
from app.sandbox.skill_packages import preflight_skills, selected_sources
from app.schemas import RunRequest
from app.services import RunService
from app.skills import SkillRegistry
from sandbox_helpers import sandbox, settings


ROOT = Path(__file__).resolve().parents[1]


def package(root, name, requires="sandbox_enabled"):
    directory = root / "skills" / name
    directory.mkdir(parents=True)
    (directory / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: Test\nmetadata:\n  requires: {requires}\n---\n"
    )
    (directory / "font.ttf").write_bytes(b"asset")
    return directory


def test_plan_reuse_and_rebuild(sandbox, tmp_path, monkeypatch):
    for name in ("first", "second", "hidden"):
        package(tmp_path, name)
    ids = ["first", "second"]
    reads = []
    original = Path.open

    def track(path, *args, **kwargs):
        if path.suffix == ".ttf" and args and args[0] == "rb":
            reads.append(path)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", track)
    config = sandbox.config
    plan = preflight_skills(config, ids)
    catalog = skill_catalog(selected_sources(config, ids))
    assert catalog.read("/first/SKILL.md").error is None
    assert catalog.read("/hidden/SKILL.md").error
    assert not reads
    scope = dict(user_id="user", thread_id="chat", run_id="run")
    sandbox.guard(scope).skill_upload = plan
    with sandbox.manager.operation(scope, (("/skills/first/only", b"wrong"),)) as handle:
        assert len(reads) == 2
        assert {p.name for p in handle.skills_directory.iterdir()} == set(ids)
        assert not (handle.skills_directory / "first/only").exists()
    with sandbox.manager.operation(scope) as reused:
        assert handle is reused
        assert len(reads) == 2
    sandbox.provider.kill(handle.sandbox_id)
    with sandbox.manager.operation(scope) as rebuilt:
        assert rebuilt.sandbox_id != handle.sandbox_id
        assert len(reads) == 4
        assert {p.name for p in rebuilt.skills_directory.iterdir()} == set(ids)


@pytest.mark.parametrize("existing", [False, True])
def test_reject_before_reservation(tmp_path, monkeypatch, existing):
    package(tmp_path, "first")
    package(tmp_path, "second")
    config = settings(tmp_path)
    ids = ["first", "second"]
    config.sandbox_skills_max_bytes = preflight_skills(config, ids).total_bytes - 1
    service = RunService()
    monkeypatch.setattr("app.services.get_settings", lambda: config)

    def thread(*args):
        assert existing, "invalid new selection persisted"
        return {"active_skill_ids": ids, "thread_id": "chat"}

    monkeypatch.setattr("app.services.business_store.get_or_create_thread", thread)
    request = RunRequest(user_id="alice", agent_role="director", thread_id="chat" if existing else None,
                         content=[{"type": "text", "text": "test"}],
                         active_skill_ids=[] if existing else ids)
    with pytest.raises(HTTPException) as error:
        asyncio.run(service.prepare_run(request))
    assert error.value.status_code == 422
    assert "SANDBOX_SKILLS_MAX_BYTES" in error.value.detail


def test_capabilities_and_metadata_refresh(tmp_path):
    config = settings(tmp_path)
    path = package(tmp_path, "video", "sandbox_enabled, video_generation_enabled") / "SKILL.md"
    with pytest.raises(ValueError, match="VIDEO_GENERATION_ENABLED"):
        preflight_skills(config, ["video"])
    config.video_generation_enabled = True
    assert preflight_skills(config, ["video"]).total_bytes > 0
    path.write_text(path.read_text().replace("video_generation_enabled", "unsupported"))
    assert not SkillRegistry(config).list()


def test_real_evaluation_combination_and_runtime_files():
    config = settings(ROOT)
    config.ppt_generation_enabled = True
    ids = ["input-lab-nicholl", "input-script-evaluation", "input-lab-story-scoring",
           "input-lab-novel-adaptation", "ppt-generation"]
    plan = preflight_skills(config, ids)
    assert plan.total_bytes < 64 * 1024 * 1024
    assert any(path == "/skills/ppt-generation/runtime.json" for path, _, _ in plan.entries)
    config.sandbox_skills_max_bytes = plan.total_bytes
    with pytest.raises(ValueError, match="SANDBOX_SKILLS_MAX_BYTES"):
        preflight_skills(config, ids + ["input-lab-audit"])


def test_text_only_evaluation_stays_available_without_sandbox():
    config = settings(ROOT)
    config.sandbox_enabled = False
    assert preflight_skills(config, ["input-script-evaluation"]).total_bytes == 0
    with pytest.raises(ValueError, match="SANDBOX_ENABLED"):
        preflight_skills(config, ["input-lab-nicholl"])


def test_upload_rechecks_resource_size(tmp_path):
    directory = package(tmp_path, "first")
    plan = preflight_skills(settings(tmp_path), ["first"])
    (directory / "font.ttf").write_bytes(b"larger resource")
    with pytest.raises(ValueError, match="changed after preflight"):
        dict(plan)
