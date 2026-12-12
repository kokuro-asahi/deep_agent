"""Exercise the imported story scorer as an isolated, publishable skill package."""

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
SKILL_ID = "input-lab-story-scoring"
SETTINGS = SimpleNamespace(agent_filesystem_root=str(ROOT), agent_skills_paths=("skills",))


def test_skill_is_discoverable_readonly_and_ships_all_execution_resources():
    registry = SkillRegistry(SETTINGS)
    skill = next(skill for skill in registry.list() if skill.id == SKILL_ID)
    assert skill.name == "电影剧本故事质量评分"
    assert registry.paths_for([SKILL_ID]) == ["/skills/input-lab-story-scoring/"]
    catalog, files = selected_skills_backend(SETTINGS, (SKILL_ID,))
    package = dict(files)
    prefix = f"/skills/{SKILL_ID}/"
    for relative in ("SKILL.md", "requirements.txt", "references/rubric.md", "references/report.md",
                     "references/environment.md", "scripts/render_report.py", "scripts/extract_pdf.py", "scripts/tools.py",
                     "assets/fonts/YingpuSans-Regular.ttf", "assets/fonts/YingpuSans-Bold.ttf",
                     "assets/fonts/OFL-NotoSansSC.txt"):
        assert package[prefix + relative]
    assert not catalog.read(f"/{SKILL_ID}/references/rubric.md").error
    assert catalog.write(f"/{SKILL_ID}/SKILL.md", "overwrite").error
    assert catalog.read("/enterprise-policy/SKILL.md").error
    assert [tool.__name__ for tool in SkillToolRegistry(SETTINGS).tools_for((SKILL_ID,))] == ["submit_story_report"]
    # The existing evaluation skill and this skill must fit together with PPT.
    _, combined = selected_skills_backend(SETTINGS, (SKILL_ID, "input-script-evaluation", "ppt-generation"))
    assert sum(len(content) for _, content in combined) < 64 * 1024 * 1024


@pytest.fixture(scope="module")
def package(tmp_path_factory):
    """Copy the uploaded package away from the repository and sibling skills."""
    root = tmp_path_factory.mktemp("story-scoring-package")
    _, files = selected_skills_backend(SETTINGS, (SKILL_ID,))
    for name, content in files:
        path = root / name.lstrip("/")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    return root / "skills" / SKILL_ID


def render(package, tmp_path, *, data=None, extra=(), fixture=True):
    pytest.importorskip("reportlab")
    pytest.importorskip("pypdf")
    source = package / "assets/sample-report.json"
    if data is not None:
        source = tmp_path / "input.json"
        source.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    output = tmp_path / "故事质量评估.pdf"
    command = [sys.executable, str(package / "scripts/render_report.py"), str(source), str(output)]
    if fixture:
        command.append("--allow-fixture")
    result = subprocess.run([*command, *map(str, extra)], cwd=tmp_path,
                            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
                            capture_output=True, text=True, timeout=60)
    return result, output


def pdf_text(output):
    from pypdf import PdfReader
    pdf = PdfReader(output)
    return pdf, "\n".join(page.extract_text() or "" for page in pdf.pages)


def test_full_report_has_correct_score_chinese_content_and_delivery_manifest(package, tmp_path):
    result, output = render(package, tmp_path)
    assert result.returncode == 0, result.stderr
    summary = json.loads(result.stdout)
    pdf, text = pdf_text(output)
    assert summary["status"] == "succeeded" and summary["path"] == str(output)
    assert summary["total_score"] == "66.9" and summary["grade"] == "基本成立"
    assert summary["mode"] == "full" and summary["pages"] == len(pdf.pages) > 1
    manifest = SandboxManifest.model_validate_json(Path(summary["manifest_path"]).read_text())
    assert manifest.files[0].path == str(output)
    assert summary["files"] == [{"path": str(output)}]
    assert all(section in text for section in ("关灯以前", "分项评分总览", "剧本定位", "核心修改意见", "评估结论"))
    # All ten diagnoses and the source scene evidence survive Chinese font embedding.
    sample = json.loads((package / "assets/sample-report.json").read_text())
    compact = "".join(text.split())
    assert all("".join(entry["assessment"].split()) in compact for entry in sample["dimensions"].values())
    assert "第 78 场" in text and "66.9" in text
    before = output.read_bytes()
    repeated, _ = render(package, tmp_path)
    assert repeated.returncode != 0 and output.read_bytes() == before


def test_partial_report_keeps_unscored_dimensions_without_total(package, tmp_path):
    data = json.loads((package / "assets/sample-report.json").read_text())
    data.update(mode="partial", screenplay_check={"status": "partial", "basis": "只收到前半稿"})
    data["project"]["scope"] = "仅评估前半稿，高潮与结局待全文复核。"
    for key in ("D08", "D09", "D10"):
        data["dimensions"][key].update(score=None, evidence=[])
    result, output = render(package, tmp_path, data=data)
    assert result.returncode == 0, result.stderr
    summary = json.loads(result.stdout)
    assert summary["mode"] == "partial"
    assert summary["total_score"] is None and summary["grade"] is None
    _, text = pdf_text(output)
    assert "阶段性诊断" in text and "待评" in text and "仅评估前半稿" in text
    assert "/ 100" not in text


def test_fixture_requires_explicit_flag(package, tmp_path):
    result, output = render(package, tmp_path, fixture=False)
    assert result.returncode != 0 and "--allow-fixture" in result.stderr
    assert not output.exists() and not output.with_suffix(".manifest.json").exists()


def test_existing_manifest_and_input_are_never_overwritten(package, tmp_path):
    manifest = tmp_path / "existing.json"
    manifest.write_text('{"existing":true}')
    result, output = render(package, tmp_path, extra=("--manifest", manifest))
    assert result.returncode != 0 and not output.exists()
    assert manifest.read_text() == '{"existing":true}'
    source = package / "assets/sample-report.json"
    before = source.read_bytes()
    result, output = render(package, tmp_path, extra=("--manifest", source))
    assert result.returncode != 0 and not output.exists() and source.read_bytes() == before


def test_custom_manifest_is_publishable(package, tmp_path):
    manifest = tmp_path / "delivery/manifest.json"
    result, output = render(package, tmp_path, extra=("--manifest", manifest))
    assert result.returncode == 0, result.stderr
    summary = json.loads(result.stdout)
    assert summary["manifest_path"] == str(manifest)
    parsed = SandboxManifest.model_validate_json(manifest.read_text())
    assert parsed.files[0].path == str(output)


def test_invalid_score_does_not_create_delivery_files(package, tmp_path):
    data = json.loads((package / "assets/sample-report.json").read_text())
    data["dimensions"]["D01"]["score"] = 5.5
    result, output = render(package, tmp_path, data=data)
    assert result.returncode != 0 and "D01.score" in result.stderr
    assert not output.exists() and not output.with_suffix(".manifest.json").exists()


def test_fallback_extractor_preserves_pdf_page_anchors(package, tmp_path):
    result, output = render(package, tmp_path)
    assert result.returncode == 0, result.stderr
    text_path = tmp_path / "material.txt"
    result = subprocess.run([sys.executable, str(package / "scripts/extract_pdf.py"), str(output), str(text_path)],
                            cwd=tmp_path, capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    pdf, _ = pdf_text(output)
    text = text_path.read_text()
    assert all(f"--- PDF 第 {number} 页 ---" in text for number in range(1, len(pdf.pages) + 1))
    assert "关灯以前" in text and "评估结论" in text
