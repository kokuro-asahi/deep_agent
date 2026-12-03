from pathlib import Path
from types import SimpleNamespace

import pytest

from app.sandbox.backend import selected_skills_backend
from app.skills import SkillRegistry


def _settings(root, sources=("skills",)):
    return SimpleNamespace(agent_filesystem_root=str(root), agent_skills_paths=sources)


def _entry(path, name="workbench", extra=""):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"---\nname: {name}\ndescription: Test package.\n{extra}---\n")


def test_picker_only_discovers_direct_package_entries(tmp_path):
    package = tmp_path / "skills" / "workbench"
    _entry(package / "SKILL.md")
    _entry(package / ".agents/skills/camera/SKILL.md", "camera")
    _entry(tmp_path / "skills/.hidden/SKILL.md", "hidden")
    # An internal malformed entry must not break the public skill list.
    internal = package / "references/nested/SKILL.md"
    internal.parent.mkdir(parents=True)
    internal.write_text("Internal notes without public frontmatter")
    registry = SkillRegistry(_settings(tmp_path))
    assert [skill.id for skill in registry.list()] == ["workbench"]
    assert registry.paths_for(["workbench"]) == ["/skills/workbench/"]
    with pytest.raises(ValueError, match="Unknown active_skill_ids"):
        registry.paths_for(["camera"])


def test_localized_picker_name_keeps_stable_selection_id(tmp_path):
    _entry(tmp_path / "skills/workbench/SKILL.md",
           extra="metadata:\n  display_name: 导演工作台\n")
    registry = SkillRegistry(_settings(tmp_path))
    skill = registry.list()[0]
    assert skill.public_dict() == {
        "id": "workbench", "name": "导演工作台", "description": "Test package.",
        "enabled_by_default": False,
    }
    assert registry.paths_for(["workbench"]) == ["/skills/workbench/"]


def test_multiple_configured_sources_still_discover_public_skills(tmp_path):
    _entry(tmp_path / "skills/first/SKILL.md", "first")
    _entry(tmp_path / "shared/skills/second/SKILL.md", "second")
    registry = SkillRegistry(_settings(tmp_path, ("skills", "shared/skills")))
    assert [skill.id for skill in registry.list()] == ["first", "second"]


def test_director_package_ships_internal_rules_without_exposing_them():
    root = Path(__file__).resolve().parents[1]
    config = _settings(root)
    skills = {skill.id: skill for skill in SkillRegistry(config).list()}
    assert skills["director-workbench"].name == "导演工作台"
    assert not {"camera", "blocking", "character-design", "continuity"} & skills.keys()
    catalog, files = selected_skills_backend(config, ("director-workbench",))
    contents = dict(files)
    prefix = "/skills/director-workbench/"
    for relative in ("SKILL.md", "AGENTS.md", ".codex/director.md", ".codex/runtime.md",
                     ".codex/agents/film-reviewer.toml",
                     ".agents/skills/camera/SKILL.md",
                     ".agents/skills/previz/scripts/previz.py"):
        assert prefix + relative in contents
    assert len([path for path in contents if path.endswith("/SKILL.md")]) == 21
    assert not catalog.read("/director-workbench/.agents/skills/camera/SKILL.md").error
    assert catalog.write("/director-workbench/SKILL.md", "changed").error
