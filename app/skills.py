"""Discovery and validation for locally configured DeepAgents skills."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from functools import lru_cache
import logging
from pathlib import Path

import yaml

from app.config import Settings, get_settings


logger = logging.getLogger(__name__)
CAPABILITIES = frozenset({
    "sandbox_enabled", "subagents_enabled", "image_generation_enabled",
    "video_generation_enabled", "ppt_generation_enabled",
})


@dataclass(frozen=True)
class SkillDefinition:
    id: str
    name: str
    description: str
    path: str
    enabled_by_default: bool = False
    requires: tuple[str, ...] = ()
    delivery_dir: str = ""
    delivery_files: tuple[str, ...] = ()

    def public_dict(self) -> dict[str, str | bool]:
        result = asdict(self)
        result.pop("path")
        result.pop("requires")
        result.pop("delivery_dir")
        result.pop("delivery_files")
        return result


class SkillRegistry:
    def __init__(self, settings: Settings):
        self.settings = settings

    def list(self) -> list[SkillDefinition]:
        root = Path(self.settings.agent_filesystem_root).expanduser().resolve()
        skills: dict[str, SkillDefinition] = {}
        duplicate_ids: set[str] = set()
        for configured_path in self.settings.agent_skills_paths:
            source = (root / configured_path).resolve()
            try:
                source.relative_to(root)
            except ValueError as exc:
                raise ValueError("Skill directory must be inside AGENT_FILESYSTEM_ROOT") from exc
            if not source.is_dir():
                continue
            # Only package entrypoints are selectable. Nested SKILL.md files
            # are internal modules shipped with their parent skill package.
            for skill_file in source.glob("*/SKILL.md"):
                if skill_file.parent.name.startswith("."):
                    continue
                try:
                    stat = skill_file.stat()
                    definition = self._parse_cached(skill_file, root, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size)
                except (OSError, ValueError, yaml.YAMLError) as exc:
                    logger.warning("Skipping invalid skill package %s: %s", skill_file, exc)
                    continue
                if definition.id in skills or definition.id in duplicate_ids:
                    # Neither conflicting package is safe to select. Keep the
                    # remaining independent packages available.
                    skills.pop(definition.id, None)
                    duplicate_ids.add(definition.id)
                    logger.warning("Disabling duplicate skill id %s at %s", definition.id, skill_file)
                    continue
                skills[definition.id] = definition
        return sorted(skills.values(), key=lambda skill: skill.id)

    def paths_for(self, active_skill_ids: list[str] | tuple[str, ...]) -> list[str]:
        available = {skill.id: skill for skill in self.list()}
        missing = [skill_id for skill_id in active_skill_ids if skill_id not in available]
        if missing:
            raise ValueError(f"Unknown active_skill_ids: {', '.join(missing)}")
        return [available[skill_id].path for skill_id in active_skill_ids]

    @staticmethod
    @lru_cache(maxsize=256)
    def _parse_cached(skill_file, root, mtime_ns, ctime_ns, size):
        return SkillRegistry._parse(skill_file, root)

    @staticmethod
    def _parse(skill_file: Path, root: Path) -> SkillDefinition:
        content = skill_file.read_text(encoding="utf-8")
        if not content.startswith("---\n"):
            raise ValueError(f"Skill frontmatter is required: {skill_file}")
        _, frontmatter, _ = content.split("---", 2)
        metadata = yaml.safe_load(frontmatter) or {}
        if not isinstance(metadata, dict):
            raise ValueError(f"Skill frontmatter must be a mapping: {skill_file}")
        name = metadata.get("name")
        description = metadata.get("description")
        if not isinstance(name, str) or not name.strip() or not isinstance(description, str) or not description.strip():
            raise ValueError(f"Skill name and description are required: {skill_file}")
        ui_metadata = metadata.get("metadata")
        if ui_metadata is None:
            ui_metadata = {}
        if not isinstance(ui_metadata, dict):
            raise ValueError(f"Skill metadata must be a mapping: {skill_file}")
        display_name = ui_metadata.get("display_name", name)
        if not isinstance(display_name, str) or not display_name.strip():
            raise ValueError(f"Skill display name must be a nonempty string: {skill_file}")
        raw = ui_metadata.get("requires", "")
        if not isinstance(raw, str):
            raise ValueError("metadata.requires must be a comma-separated string")
        requires = tuple(key.strip().lower() for key in raw.split(",") if key.strip())
        if set(requires) - CAPABILITIES:
            raise ValueError(f"Unknown capability in {skill_file}")
        delivery_dir = ui_metadata.get("delivery_dir", "")
        files = ui_metadata.get("delivery_files", "")
        if not isinstance(delivery_dir, str) or not isinstance(files, str):
            raise ValueError("Invalid delivery metadata")
        extensions = tuple(ext.strip().lower() for ext in files.split(",") if ext.strip())
        if delivery_dir or files:
            if (not delivery_dir.startswith("/workspace/") or not delivery_dir.endswith("/")
                    or len(Path(delivery_dir).parts) < 3 or ".." in Path(delivery_dir).parts
                    or not extensions or not all(ext.isalnum() for ext in extensions)):
                raise ValueError("Invalid delivery directory or extensions")
        directory = skill_file.parent.resolve()
        virtual_path = "/" + directory.relative_to(root).as_posix().strip("/") + "/"
        return SkillDefinition(
            id=name.strip(),
            name=display_name.strip(),
            description=description.strip(),
            path=virtual_path,
            requires=requires,
            delivery_dir=delivery_dir,
            delivery_files=extensions,
        )


skill_registry = SkillRegistry(get_settings())
