"""Plan uploads without retaining skill assets in graphs or reading them on reuse."""

from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from app.skills import SkillRegistry


@dataclass(frozen=True)
class UploadPlan:
    entries: tuple[tuple[str, Path | bytes, int], ...]
    total_bytes: int

    def __iter__(self):
        # Only the provider initializing a new instance consumes the plan.
        for target, source, size in self.entries:
            if isinstance(source, bytes):
                yield target, source
                continue
            if source.resolve() != source:
                raise ValueError("Sandbox skill packages cannot contain symbolic links")
            with source.open("rb") as stream:
                content = stream.read(size + 1)
            if len(content) != size:
                raise ValueError("Skill resource changed after preflight")
            yield target, content


def selected_sources(settings, ids):
    if not ids:
        return
    root = Path(settings.agent_filesystem_root).expanduser().resolve()
    available = {skill.id: skill for skill in SkillRegistry(settings).list()}
    for name in ids:
        if PurePosixPath(name).name != name or name in {".", "..", ""}:
            raise ValueError("Skill name must be a safe directory name")
        if name not in available:
            raise ValueError(f"Unknown active_skill_ids: {name}")
        skill = available[name]
        source = (root / skill.path.strip("/")).resolve()
        source.relative_to(root)
        yield skill, source


def plan_upload(settings, sources):
    from app.skill_tools import SkillToolRegistry

    limit = getattr(settings, "sandbox_skills_max_bytes", 64 * 1024 * 1024)
    entries = []
    targets = set()
    total = 0

    def add(target, source, size):
        nonlocal total
        if target in targets:
            raise ValueError(f"Runtime skill file conflicts with a packaged file: {target}")
        total += size
        if total > limit:
            raise ValueError(f"Selected skill packages exceed SANDBOX_SKILLS_MAX_BYTES ({limit} bytes)")
        targets.add(target)
        entries.append((target, source, size))

    for skill, directory in sources:
        prefix = f"/skills/{skill.id}/"
        for path in sorted(directory.rglob("*")):
            if path.is_symlink():
                raise ValueError("Sandbox skill packages cannot contain symbolic links")
            if not path.is_file() or "__pycache__" in path.parts or path.suffix == ".pyc":
                continue
            add(prefix + path.relative_to(directory).as_posix(), path, path.stat().st_size)
        for relative, data in SkillToolRegistry(settings).runtime_files_for(skill).items():
            if not isinstance(relative, str) or not isinstance(data, bytes):
                raise ValueError("Runtime skill files must use safe relative paths and bytes")
            path = PurePosixPath(relative)
            if (path.is_absolute() or ".." in path.parts or str(path) != relative
                    or not path.parts or "\\" in relative):
                raise ValueError("Runtime skill files must use safe relative paths and bytes")
            add(prefix + relative, data, len(data))
    return UploadPlan(tuple(entries), total)


def preflight_skills(settings, ids):
    sources = list(selected_sources(settings, ids))
    for skill, _ in sources:
        missing = [key.upper() for key in skill.requires if not getattr(settings, key, False)]
        if missing:
            raise ValueError(f"{skill.name} 需要启用 {', '.join(missing)}")
    if getattr(settings, "sandbox_enabled", False):
        return plan_upload(settings, sources)
    return UploadPlan((), 0)
