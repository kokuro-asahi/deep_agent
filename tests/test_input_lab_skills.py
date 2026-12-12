"""Validate standalone execution and delivery for the four imported Input Lab skills."""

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
    "input-lab-nicholl": ("input-lab-nicholl", "尼科尔剧本评估"),
    "input-lab-novel-adaptation": ("input-lab-novel-adaptation", "小说影视化分析报告"),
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


def test_nicholl_pdf_keeps_source_scores_bookmarks_and_both_deliverables(packages, tmp_path):
    pytest.importorskip("reportlab")
    pytest.importorskip("pypdf")
    package = packages["input-lab-nicholl"]
    source = tmp_path / "评估报告.md"
    source.write_bytes((package / "examples/example-report.md").read_bytes())
    output = tmp_path / "评估报告.pdf"
    summary = delivery(run(package / "scripts/render_report.py", source, "-o", output, cwd=tmp_path), [source, output])
    pdf, text = pdf_text(output)
    assert summary["pages"] == len(pdf.pages) > 3 and len(pdf.outline) == 7
    assert "河灯熄灭以前" in text and "70" in text and "第29场" in text
    assert all(name in text for name in ("人物与关系", "故事与结构", "主题与魔力"))
    assert source.read_bytes() == (package / "examples/example-report.md").read_bytes()
    before = output.read_bytes()
    repeated = run(package / "scripts/render_report.py", source, "-o", output, cwd=tmp_path)
    assert repeated.returncode != 0 and output.read_bytes() == before


@pytest.mark.parametrize("skill_id,source_name", [
    ("input-lab-audit", "examples/report-data.json"),
    ("input-lab-nicholl", "examples/example-report.md"),
])
def test_existing_manifests_prevent_rendering(packages, tmp_path, skill_id, source_name):
    pytest.importorskip("reportlab")
    pytest.importorskip("pypdf")
    package = packages[skill_id]
    manifest = tmp_path / "existing.json"
    manifest.write_text('{"existing":true}')
    output = tmp_path / "output.pdf"
    args = ([package / source_name, output] if skill_id == "input-lab-audit"
            else [package / source_name, "-o", output])
    result = run(package / "scripts/render_report.py", *args, "--manifest", manifest, cwd=tmp_path)
    assert result.returncode != 0 and not output.exists()
    assert manifest.read_text() == '{"existing":true}'


def novel_source():
    names = ("作品数据信息", "一句话介绍", "三百字简介", "故事大纲", "人物设定分析", "世界观与背景设定",
             "同类型作品优缺点对比", "影视改编多维度分析", "赛道分型对标与打分分析", "作者影视化信息汇总")
    text = "# 虚构小说改编测试报告\n\n"
    for number, name in zip(("一", "二", "三", "四", "五", "六", "七", "八", "九", "十"), names):
        text += f"## {number}、{name}\n\n仅用于格式验证，未评估真实作品。\n\n"
    return text + ("### 核验细节\n\n7. **保留编号** 的建议\n   1. 嵌套建议\n\n"
                   "| 项目 | 内容 |\n| --- | --- |\n| 书名 | 虚构故事 |\n\n[来源](https://example.com/source)\n")


def test_novel_word_preserves_ten_sections_numbering_and_required_typography(packages, tmp_path):
    pytest.importorskip("docx")
    pytest.importorskip("markdown_it")
    from docx import Document
    from docx.oxml.ns import qn

    source, output = tmp_path / "报告.md", tmp_path / "报告.docx"
    source.write_text(novel_source(), encoding="utf-8")
    package = packages["input-lab-novel-adaptation"]
    delivery(run(package / "scripts/render_report.py", source, output, cwd=tmp_path), [source, output])
    document = Document(output)
    assert len([p for p in document.paragraphs if p.style.name == "Heading 2"]) == 10
    text = "\n".join(p.text for p in document.paragraphs)
    assert "7. 保留编号" in text and "1. 嵌套建议" in text
    assert "https://example.com/source" in text
    for paragraph in document.paragraphs:
        assert paragraph.paragraph_format.left_indent.pt == 0
        assert paragraph.paragraph_format.first_line_indent.pt == 21
        assert not paragraph._p.xpath("./w:pPr/w:numPr")
        for item in paragraph.runs:
            assert item.font.name == "宋体" and item.font.size.pt == 10.5
            assert item._element.rPr.rFonts.get(qn("w:eastAsia")) == "宋体"
            if paragraph.style.name.startswith("Heading"):
                assert item.bold
    table = document.tables[0]
    assert table.cell(1, 1).text == "虚构故事"
    assert len(table._tbl.xpath("./w:tblPr/w:tblBorders/*")) == 6
    for row in table.rows:
        for cell in row.cells:
            assert cell.paragraphs[0].paragraph_format.first_line_indent.pt == 0
    before = output.read_bytes()
    repeated = run(package / "scripts/render_report.py", source, output, cwd=tmp_path)
    assert repeated.returncode != 0 and output.read_bytes() == before


def test_novel_missing_sections_do_not_produce_word_or_delivery(packages, tmp_path):
    pytest.importorskip("docx")
    source, output = tmp_path / "报告.md", tmp_path / "报告.docx"
    source.write_text("## 一、作品数据信息\n\n不完整报告\n", encoding="utf-8")
    result = run(packages["input-lab-novel-adaptation"] / "scripts/render_report.py", source, output, cwd=tmp_path)
    assert result.returncode != 0 and not output.exists() and not output.with_suffix(".manifest.json").exists()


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
