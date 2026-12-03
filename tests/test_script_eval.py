"""Validate the imported skill package and its standalone PDF delivery contract."""

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from app.config import Settings
from app.sandbox.artifacts import SandboxManifest
from app.sandbox.backend import selected_skills_backend
from app.skills import SkillRegistry


ROOT = Path(__file__).resolve().parents[1]
SKILL_ID = "yingpu-script-evaluation-agent"
SKILL = ROOT / "skills/script_eval"
SCRIPT = SKILL / "scripts/render_report.py"


def test_real_skill_package_is_discoverable_complete_and_readonly():
    settings = Settings()
    settings.agent_filesystem_root = str(ROOT)
    registry = SkillRegistry(settings)
    assert registry.paths_for([SKILL_ID]) == ["/skills/script_eval/"]
    catalog, files = selected_skills_backend(settings, (SKILL_ID, "ppt-generation"))
    package = dict(files)
    prefix = f"/skills/{SKILL_ID}"
    assert package[prefix + "/agents/screenwriting-evaluator/AGENT.md"]
    assert package[prefix + "/assets/fonts/YingpuSans-Regular.ttf"]
    assert package[prefix + "/assets/fonts/YingpuSans-Bold.ttf"]
    assert package[prefix + "/scripts/render_report.py"]
    assert sum(map(len, package.values())) > 10 * 1024 * 1024
    assert not any(name.endswith("/scripts/tools.py") for name in package)
    assert catalog.write(f"/{SKILL_ID}/SKILL.md", "overwrite").error
    assert catalog.read("/enterprise-policy/SKILL.md").error


def render_example(tmp_path, *extra):
    pytest.importorskip("reportlab")
    pytest.importorskip("pypdf")
    output = tmp_path / "评估报告.pdf"
    result = subprocess.run([sys.executable, str(SCRIPT), str(SKILL / "examples/report-data.json"),
        str(output), *map(str, extra)], cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": "", "PYTHONDONTWRITEBYTECODE": "1"},
        capture_output=True, text=True, timeout=60)
    return result, output


def test_standalone_pdf_contains_six_reviews_scores_and_publishable_manifest(tmp_path):
    result, output = render_example(tmp_path)
    assert result.returncode == 0, result.stderr
    data = json.loads(result.stdout)
    assert data["status"] == "succeeded" and data["path"] == str(output)
    manifest = SandboxManifest.model_validate_json(Path(data["manifest_path"]).read_text())
    assert manifest.files[0].path == str(output)
    assert data["files"] == [{"path": str(output)}]
    from pypdf import PdfReader
    pdf = PdfReader(output)
    text = "\n".join(page.extract_text() for page in pdf.pages)
    assert len(pdf.pages) == data["pages"] and len(pdf.pages) > 1
    assert data["body_score"] == "49.0" and data["risk_score"] == "7.3"
    assert data["overall_score"] == 60 and data["grade"] == "达标"
    assert all(role in text for role in ("编剧", "导演", "制片", "宣传", "市场", "目标观众视角"))
    assert "打分细则" in text and "优化与改写建议" in text
    before = output.read_bytes()
    repeated, _ = render_example(tmp_path)
    assert repeated.returncode != 0 and output.read_bytes() == before


def test_existing_manifest_is_not_overwritten_or_rendered_over(tmp_path):
    manifest = tmp_path / "custom.json"
    manifest.write_text('{"existing":true}')
    result, output = render_example(tmp_path, "--manifest", manifest)
    assert result.returncode != 0 and not output.exists()
    assert manifest.read_text() == '{"existing":true}'


def test_custom_manifest_path_is_returned(tmp_path):
    manifest = tmp_path / "delivery/manifest.json"
    result, output = render_example(tmp_path, "--manifest", manifest)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["manifest_path"] == str(manifest)
    assert json.loads(manifest.read_text())["files"] == [{"path": str(output)}]
