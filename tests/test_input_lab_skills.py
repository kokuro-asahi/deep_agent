"""Validate standalone execution and delivery for the audit and screenwriting skills."""

import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from app.sandbox.artifacts import SandboxManifest
from app.sandbox.backend import selected_skills_backend
from app.skill_tools import SkillToolRegistry
from app.skills import SkillRegistry


ROOT = Path(__file__).resolve().parents[1]
SETTINGS = SimpleNamespace(agent_filesystem_root=str(ROOT), agent_skills_paths=("skills",))
SKILLS = {
    "input-lab-audit": ("input-lab-audit", "电影剧本内容合规审核"),
    "input-lab-screenwriting": ("input-lab-screenwriting", "影谱 · 电影剧本创作"),
}


@pytest.mark.parametrize("skill_id", SKILLS)
def test_discovery_and_readonly_resources(skill_id):
    folder, name = SKILLS[skill_id]
    registry = SkillRegistry(SETTINGS)
    skill = next(item for item in registry.list() if item.id == skill_id)
    assert skill.name == name
    assert registry.paths_for([skill_id]) == [f"/skills/{folder}/"]
    catalog, files = selected_skills_backend(SETTINGS, (skill_id,))
    package = dict(files)
    for relative in ("SKILL.md", "references/environment.md"):
        assert package[f"/skills/{skill_id}/{relative}"]
    assert not catalog.read(f"/{skill_id}/SKILL.md").error
    assert catalog.write(f"/{skill_id}/SKILL.md", "overwrite").error
    assert catalog.read("/enterprise-policy/SKILL.md").error
    expected = ["submit_film_audit"] if skill_id == "input-lab-audit" else []
    assert [tool.__name__ for tool in SkillToolRegistry(SETTINGS).tools_for((skill_id,))] == expected


@pytest.fixture(scope="module")
def packages(tmp_path_factory):
    """Run with only the selected resources copied outside the repository."""
    directory = tmp_path_factory.mktemp("input-lab-packages")
    _, files = selected_skills_backend(SETTINGS, tuple(SKILLS))
    assert sum(len(content) for _, content in files) < 64 * 1024 * 1024
    for name, content in files:
        path = directory / name.lstrip("/")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    return {skill_id: directory / "skills" / skill_id for skill_id in SKILLS}


def run(script, *args, cwd):
    return subprocess.run([sys.executable, str(script), *map(str, args)], cwd=cwd,
                          env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
                          capture_output=True, text=True, timeout=90)


def delivery(result, expected):
    assert result.returncode == 0, result.stderr
    summary = json.loads(result.stdout)
    assert summary["status"] == "succeeded"
    manifest = SandboxManifest.model_validate_json(Path(summary["manifest_path"]).read_text())
    paths = [Path(item.path) for item in manifest.files]
    assert paths == list(expected)
    assert summary["files"] == [{"path": str(path)} for path in paths]
    assert all(path.is_file() for path in paths)
    return summary


def pdf_text(path):
    from pypdf import PdfReader
    reader = PdfReader(path)
    return reader, "".join("".join((page.extract_text() or "").split()) for page in reader.pages)


@pytest.mark.parametrize("coverage", ["full", "partial"])
def test_audit_scores_and_scoped_reports_are_publishable(packages, tmp_path, coverage):
    pytest.importorskip("reportlab")
    pytest.importorskip("pdfrw")
    pytest.importorskip("pypdf")
    package = packages["input-lab-audit"]
    data = json.loads((package / "examples/report-data.json").read_text())
    data["coverage"] = coverage
    source = tmp_path / "review.json"
    source.write_text(json.dumps(data, ensure_ascii=False))
    output = tmp_path / "合规审核.pdf"
    summary = delivery(run(package / "scripts/render_report.py", source, output, cwd=tmp_path), [output])
    pdf, text = pdf_text(output)
    assert summary["pages"] == len(pdf.pages) > 2
    assert summary["coverage"] == coverage
    assert summary["total_score"] == ("1.9" if coverage == "full" else None)
    assert "雨夜归程" in text and "第2场" in text and "车厢里接连响起尖叫" in text
    if coverage == "partial":
        assert "未评定" in text
    else:
        assert "1.9" in text and summary["grade"] == "低风险"
    before = output.read_bytes()
    repeated = run(package / "scripts/render_report.py", source, output, cwd=tmp_path)
    assert repeated.returncode != 0 and output.read_bytes() == before


def test_existing_manifest_prevents_audit_rendering(packages, tmp_path):
    pytest.importorskip("reportlab")
    pytest.importorskip("pypdf")
    package = packages["input-lab-audit"]
    manifest = tmp_path / "existing.json"
    manifest.write_text('{"existing":true}')
    output = tmp_path / "output.pdf"
    result = run(package / "scripts/render_report.py", package / "examples/report-data.json",
                 output, "--manifest", manifest, cwd=tmp_path)
    assert result.returncode != 0 and not output.exists()
    assert manifest.read_text() == '{"existing":true}'


def test_screenwriting_keeps_versions_approval_and_dependency_rechecks(packages, tmp_path):
    script = packages["input-lab-screenwriting"] / "scripts/project.py"
    project, source = tmp_path / "project", tmp_path / "draft.md"
    source.write_text("# 故事设置\n主角必须在末班船出发前作出选择。", encoding="utf-8")
    saved = json.loads(run(script, project, "save", "setup", source, cwd=tmp_path).stdout)
    delivery_result = run(script, project, "publish", saved["ref"], cwd=tmp_path)
    republished = delivery(delivery_result, [Path(saved["file"])])
    assert republished["manifest_path"] != saved["manifest_path"]
    assert saved["ref"] == "setup@v001" and saved["approved"] is False
    first_bytes = Path(saved["file"]).read_bytes()
    run(script, project, "accept", saved["ref"], cwd=tmp_path)
    synopsis = run(script, project, "save", "synopsis", source, "--basis", saved["ref"], "--approved", cwd=tmp_path)
    assert synopsis.returncode == 0, synopsis.stderr
    source.write_text("# 新设置\n主角改为先救人再赶船。", encoding="utf-8")
    second = run(script, project, "save", "setup", source, "--parent", saved["ref"], "--approved", cwd=tmp_path)
    assert second.returncode == 0, second.stderr
    status_result = run(script, project, "status", "--history", cwd=tmp_path)
    assert status_result.returncode == 0, status_result.stderr
    status = json.loads(status_result.stdout)
    assert len(status["setup"]["history"]) == 2
    assert status["synopsis"]["latest"]["recheck"] == {"setup@v001": "setup@v002"}
    assert Path(saved["file"]).read_bytes() == first_bytes
    for path in (saved["manifest_path"], json.loads(second.stdout)["manifest_path"]):
        manifest = SandboxManifest.model_validate_json(Path(path).read_text())
        assert len(manifest.files) == 1


def test_screenwriting_rejects_unscoped_partial_draft(packages, tmp_path):
    source = tmp_path / "fragment.md"
    source.write_text("# 第一场\n片段正文", encoding="utf-8")
    result = run(packages["input-lab-screenwriting"] / "scripts/project.py", tmp_path / "project",
                 "save", "screenplay", source, "--coverage", "partial", cwd=tmp_path)
    assert result.returncode != 0 and not (tmp_path / "project").exists()
