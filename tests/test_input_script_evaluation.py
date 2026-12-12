"""Exercise the selected skill package and its real PDF delivery contract."""

from decimal import Decimal, ROUND_HALF_UP
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from types import SimpleNamespace

import pytest

from app.sandbox.artifacts import SandboxManifest
from app.sandbox.backend import selected_skills_backend
from app.skill_tools import SkillToolRegistry
from app.skills import SkillRegistry


ROOT = Path(__file__).resolve().parents[1]
SKILL_ID = "input-script-evaluation"
SETTINGS = SimpleNamespace(agent_filesystem_root=str(ROOT), agent_skills_paths=("skills",))
WEIGHTS = (10, 15, 10, 10, 15, 10, 10, 10, 5, 5)


@pytest.fixture(scope="module")
def package(tmp_path_factory):
    pytest.importorskip("reportlab")
    pytest.importorskip("pypdf")
    pytest.importorskip("PIL")
    directory = tmp_path_factory.mktemp("script-evaluation-package")
    _, files = selected_skills_backend(SETTINGS, (SKILL_ID,))
    assert sum(len(content) for _, content in files) < 64 * 1024 * 1024
    for name, content in files:
        path = directory / name.lstrip("/")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    return directory / "skills" / SKILL_ID


def report_text(package, scores=None, grade=None, track="A", p0=True):
    text = (package / "examples/example-report.md").read_text(encoding="utf-8")
    if scores is not None:
        index = 0

        def replace_row(match):
            nonlocal index
            score, weight = scores[index], WEIGHTS[index]
            index += 1
            weighted = "待评" if score is None else f"{score * weight / 10:.1f}"
            return f"| {match[1]} | {weight}% | {'待评' if score is None else score} | {weighted} | {match[2]} |"

        text = re.sub(r"^\| ([^|]+) \| \d+% \| [^|]+ \| [^|]+ \| ([^|]+) \|$",
                      replace_row, text, flags=re.M)
        assert index == 10
        total = None if None in scores else int(
            (sum(Decimal(score) * weight for score, weight in zip(scores, WEIGHTS)) / 10)
            .quantize(Decimal("1"), rounding=ROUND_HALF_UP)
        )
        total_text = "**总分待定**" if total is None else f"**总分 {total} / 100**"
        text = re.sub(r"^\*\*总分.*\*\*$", total_text, text, flags=re.M)
    if grade:
        text = re.sub(r"^- \*\*综合评级\*\*.*$", f"- **综合评级**　{grade}", text, flags=re.M)
    if not p0:
        text = re.sub(r"### P0 核心必改\n.*?(?=### P1|### P2|\Z)", "", text, flags=re.S)
    if track == "B":
        text = text.split("## 五、修改方案")[0]
        text = text.replace("### 核心优势", "### 可留创意种子").replace("### 核心劣势", "### 核心失灵症结")
        text = re.sub(r"### 可留创意种子\n.*?(?=### 核心失灵症结)",
                      "### 可留创意种子\n\n仅可保留印刷店的生活观察，重新建立冲突。\n\n", text, flags=re.S)
        text = re.sub(r"(### 评估结论\n)[^\n]+", r"\1已读场次主要靠说明推动，人物的行动与阻力未能建立。**建议重新建立故事核。**", text)
        text += """## 五、重建前置门槛

### 为什么要重建

已读场次主要依赖解释推进，需重新建立人物的行动与阻力。

### 可留作重写的创意种子

仅保留印刷店的生活观察，重新建立冲突。

### 从零立戏前置动作

1. **主角** 明确必须行动的主角和不能拖延的现实代价。
2. **对手** 建立具体且持续的对抗与阻力。
3. **行动** 让人物通过行动尝试解决冲突，并承担后果。
"""
    return text


def render(package, directory, text, *extra):
    source, output = directory / "报告.md", directory / "报告.pdf"
    source.write_text(text, encoding="utf-8")
    result = subprocess.run(
        [sys.executable, "-X", "utf8", str(package / "scripts/render_report.py"),
         str(source), "-o", str(output), *map(str, extra)], cwd=directory,
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}, capture_output=True, text=True, timeout=90,
    )
    return result, source, output


def assert_delivery(result, source, output, total, grade, track, manifest_path=None):
    from pypdf import PdfReader

    assert result.returncode == 0, result.stderr
    summary = json.loads(result.stdout)
    assert summary["status"] == "succeeded"
    assert (summary["total_score"], summary["grade"], summary["track"]) == (total, grade, track)
    assert summary["path"] == str(output)
    manifest_path = manifest_path or output.with_suffix(".manifest.json")
    assert summary["manifest_path"] == str(manifest_path)
    manifest = SandboxManifest.model_validate_json(manifest_path.read_text())
    assert [item.path for item in manifest.files] == [str(source), str(output)]
    assert summary["files"] == [{"path": str(source)}, {"path": str(output)}]
    pdf = PdfReader(output)
    assert summary["pages"] == len(pdf.pages) > 3
    assert len(pdf.outline) == 7
    text = "".join("".join((page.extract_text() or "").split()) for page in pdf.pages)
    assert "纸上那一站" in text and "电影化叙事" in text
    assert ("重建前置门槛" if track == "B" else "修改方案") in text
    if total is None:
        assert "总分待定" in text
    return text


def test_skill_is_discoverable_and_self_contained(package):
    skill = next(item for item in SkillRegistry(SETTINGS).list() if item.id == SKILL_ID)
    assert skill.name == "影谱剧本评估"
    assert SkillToolRegistry(SETTINGS).tools_for((SKILL_ID,)) == []
    assert (package / "references/environment.md").is_file()
    catalog, _ = selected_skills_backend(SETTINGS, (SKILL_ID,))
    assert not catalog.read(f"/{SKILL_ID}/SKILL.md").error
    assert catalog.write(f"/{SKILL_ID}/SKILL.md", "overwrite").error


def test_sample_renders_and_publishes_both_deliverables(package, tmp_path):
    original = report_text(package)
    result, source, output = render(package, tmp_path, original)
    assert_delivery(result, source, output, 74, "B 档", "A")
    assert source.read_text() == original


@pytest.mark.parametrize("score,grade", [(9, "S 档"), (8, "A 档")])
def test_mature_drafts_can_omit_p0(package, tmp_path, score, grade):
    text = report_text(package, [score] * 10, grade, p0=False)
    result, source, output = render(package, tmp_path, text)
    pdf_text = assert_delivery(result, source, output, score * 10, grade, "A")
    assert "核心必改" not in pdf_text


@pytest.mark.parametrize("scores,grade,error", [
    ([9] * 10, "S 档", "存在 P0 核心必改"),
    ([4] * 10, "D 档", "D 档须使用"),
])
def test_contradictory_scores_and_routes_produce_no_files(package, tmp_path, scores, grade, error):
    result, _, output = render(package, tmp_path, report_text(package, scores, grade))
    assert result.returncode != 0 and error in result.stderr
    assert not result.stdout.strip()
    assert not output.exists() and not output.with_suffix(".manifest.json").exists()


@pytest.mark.parametrize("pending", [None, 1, 3])
def test_rebuilding_supports_complete_and_partial_evaluations(package, tmp_path, pending):
    scores = [4] * 10
    if pending is not None:
        scores[pending] = None
    grade = "D 档" if pending is None else "待定｜建议重立故事核"
    result, source, output = render(package, tmp_path, report_text(package, scores, grade, track="B"))
    assert_delivery(result, source, output, 40 if pending is None else None,
                    "D 档" if pending is None else "待定", "B")


def test_partial_standard_report_remains_unscored(package, tmp_path):
    scores = [8, 6, 8, None, 8, 7, 7, 8, 8, 8]
    result, source, output = render(package, tmp_path,
                                    report_text(package, scores, "待定｜补齐核心短板后再评"))
    assert_delivery(result, source, output, None, "待定", "A")


@pytest.mark.parametrize("existing", ["pdf", "manifest"])
def test_existing_deliverables_are_preserved(package, tmp_path, existing):
    output = tmp_path / "报告.pdf"
    manifest = output.with_suffix(".manifest.json")
    protected = output if existing == "pdf" else manifest
    protected.write_bytes(b"previous-version")
    result, _, _ = render(package, tmp_path, report_text(package))
    assert result.returncode != 0 and "已存在" in result.stderr
    assert protected.read_bytes() == b"previous-version"
    assert not (manifest if existing == "pdf" else output).exists()


def test_custom_manifest_is_serialized_and_reusable_for_delivery(package, tmp_path):
    manifest = tmp_path / "清单" / "本次交付.json"
    result, source, output = render(package, tmp_path, report_text(package), "--manifest", manifest)
    assert_delivery(result, source, output, 74, "B 档", "A", manifest)
    before = output.read_bytes(), manifest.read_bytes()
    repeated, _, _ = render(package, tmp_path, report_text(package), "--manifest", manifest)
    assert repeated.returncode != 0
    assert (output.read_bytes(), manifest.read_bytes()) == before
