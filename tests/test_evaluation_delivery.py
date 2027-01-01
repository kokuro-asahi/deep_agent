"""Also runnable as a standalone offline sandbox smoke test."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1] / "skills"


def sample(kind):
    spec = (ROOT / f"input-{kind}-evaluation/references/report-spec.md").read_text(encoding="utf-8")
    if kind == "character":
        return dict(title="归途", markdown=spec.split("```markdown")[1].split("```")[0].replace("X.X", "8.0"),
                    center="主角名", people=[dict(name="主角名", role="父亲"), dict(name="配角A", role="女儿")],
                    links=[dict(source="主角名", target="配角A", relation="父女", action="共同回家")],
                    spotlight=dict(title="全剧人物关系网整体评价", body="两人共同回家。"))
    review = dict(headline="人物选择", paragraphs=["主角返回故乡。"])
    point = dict(head="选择", body="两人共同回家。")
    scores = {}
    tables = {}
    for key, score, maximum in (("ip", 5, 10), ("story", 24, 30), ("char", 27, 30), ("struct", 25, 30)):
        scores[key] = dict(score=score, max=maximum, note="简评")
        tables[key] = dict(score=score, max=maximum, grade_note="暂评", summary="分析",
                           rows=[dict(group="叙事", item="选择", rating="良", analysis="理由充分")])
    data = dict(
        meta=dict(title="归途", subtitle="前两集评估", sample_scope="前两集", sample_note="未见结局",
                  basis_line="依据前两集", outline_only=False),
        verdict=dict(total_score=81, grade="A", policy_gate="yellow", policy_label="风险待核实",
                     revision_mode="常规精修", score_note="暂评", scores=scores,
                     overall_summary="关系清晰", closing_summary="先核实风险"),
        character_map=dict(nodes=[dict(id="n1", name="甲", sub="父亲", tier="core")],
                           edges=[dict(src="n1", dst="n2", top="父女", bot="回家")],
                           highlights=[dict(tag="家庭", title="父女", body="和解")]),
        perspectives={k: [point] for k in ("audience_pros", "audience_risks", "platform_pros", "platform_risks")},
        overview_report=dict(story_review=review, char_review=review,
            benchmarks_10=[dict(item="主题", status="过关", note="明确")], struct_pros=[point],
            struct_cons=[point], episodes=[dict(ep="第一集", title="回家", summary="返乡", rhythm="平稳")],
            comps=[], market_temp="未核实", policy_window=[], swot={k: [point] for k in "swot"},
            compliance=dict(badge="待核实", paragraphs=["核实后推进"], items=[]),
            revisions=dict(batch1_intro="补充动机", demos=[], batch2=[], batch3=[]),
            next_steps=dict(materials=[], offline=[])),
        appendix_tables=tables,
        companion_md=dict(character_relations_md="父女", scene_dissection_md="第一场见面", sources_md="未核实"),
    )
    data["basic_info"] = [dict(idx=i, group="basic", label=f"资料{i}", value="未提供") for i in range(1, 22)]
    data["character_map"]["nodes"].append(dict(id="n2", name="乙", sub="女儿", tier="core"))
    data["overview_report"]["benchmarks_10"] *= 10
    for key, n in zip(("ip", "story", "char", "struct"), (7, 11, 7, 8)):
        data["appendix_tables"][key]["rows"] *= n
    return data


TV = ROOT / "input-tv-evaluation/scripts"


def write_parts(directory, data):
    parts = directory / "parts"
    parts.mkdir()
    content = dict(data)
    content.update(content.pop("overview_report"))
    for name, table in content.pop("appendix_tables").items():
        content[f"appendix_{name}"] = table
    for name, text in content.pop("companion_md").items():
        (parts / (name.removesuffix("_md") + ".md")).write_text(text, encoding="utf-8")
    for name, value in content.items():
        (parts / f"{name}.json").write_text(json.dumps(value), encoding="utf-8")
    return parts


def test_partial_tv_report(tmp_path):
    parts = write_parts(tmp_path, sample("tv"))
    spec = (TV.parent / "references/report-spec.md").read_text(encoding="utf-8")
    assert all(path.name in spec for path in parts.iterdir())
    cmd = [sys.executable, TV / "build_report.py", tmp_path]
    (parts / "episodes.json").unlink()
    assert json.loads(subprocess.check_output(cmd + ["--check"]))["missing"] == ["episodes.json"]
    assert subprocess.run(cmd, capture_output=True).returncode
    (parts / "episodes.json").write_text("[{", encoding="utf-8")
    failed = subprocess.run(cmd + ["--check"], capture_output=True, text=True)
    assert failed.returncode and "episodes.json" in failed.stderr
    assert not list(tmp_path.glob("report-*"))
    (parts / "episodes.json").write_text("[]", encoding="utf-8")
    assert json.loads(subprocess.check_output(cmd + ["--check"]))["status"] == "checked"


def smoke(tmp_path):
    from pypdf import PdfReader

    scripts = ROOT / "input-character-evaluation/scripts"
    spec = importlib.util.spec_from_file_location("character", scripts / "tools.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    class Context:
        def render(self, directory, payload, *, report_name, **kwargs):
            stem = tmp_path / "－".join(report_name)
            src = stem.with_suffix(".json")
            src.write_text(json.dumps(payload), encoding="utf-8")
            cmd = [sys.executable, scripts / "render_report.py", src, stem.with_suffix(".pdf")]
            return json.loads(subprocess.check_output(cmd))

    character = module.create_tools(Context())[0](sample("character"))
    write_parts(tmp_path, sample("tv"))
    # AGS may omit image environment variables on individual commands.
    env = os.environ.copy()
    if Path("/opt/ms-playwright").is_dir():
        env.pop("PLAYWRIGHT_BROWSERS_PATH", None)
        env["XDG_CACHE_HOME"] = str(tmp_path / "empty-cache")
    tv = json.loads(subprocess.check_output([sys.executable, TV / "build_report.py", "."], cwd=tmp_path, env=env))
    for result, suffixes in [(character, [".pdf"]), (tv, [".pdf", ".md"])]:
        assert result["status"] == "succeeded"
        assert result["pages"] >= 4
        manifest = Path(result["manifest_path"])
        assert json.loads(manifest.read_text()) == dict(version=1, files=result["files"])
        files = [Path(f["path"]) for f in result["files"]]
        assert [f.suffix for f in files] == suffixes
        assert all(f.is_file() for f in files)
        assert "归途" in PdfReader(files[0]).pages[0].extract_text()
        if result is tv:
            assert manifest.is_absolute() and all(path.is_absolute() for path in files)
            assert result["pages"] == 15
            assert "第一场见面" in files[1].read_text(encoding="utf-8")
            subprocess.check_output([sys.executable, TV / "analyze_tv_script.py", files[0]])
        print(files, result["pages"])


def test_delivery(tmp_path):
    import pytest
    pytest.importorskip("pypdf")
    pytest.importorskip("reportlab")
    pytest.importorskip("playwright.sync_api")
    smoke(tmp_path)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        smoke(Path(directory))


def test_selected_packages():
    from types import SimpleNamespace
    from app.skill_tools import SkillToolRegistry
    from app.sandbox.skill_packages import preflight_skills

    settings = SimpleNamespace(agent_filesystem_root=str(ROOT.parent), agent_skills_paths=("skills",),
                               sandbox_enabled=True)
    ids = ("input-script-evaluation", "input-character-evaluation", "input-tv-evaluation")
    plan = preflight_skills(settings, ids)
    assert plan.total_bytes <= 64 * 1024**2
    for target, _, _ in plan.entries:
        if target.startswith(tuple(f"/skills/{skill}/" for skill in ids[1:])):
            assert not target.endswith((".ttf", ".ttf.gz", ".otf", ".ttc"))
    tools = SkillToolRegistry(settings).tools_for(ids)
    assert {tool.__name__ for tool in tools} == {"submit_character_report"}

def test_tv_layout_limits(tmp_path):
    data = sample("tv")
    data["overview_report"]["episodes"] *= 13
    data["character_map"]["highlights"] *= 4
    write_parts(tmp_path, data)
    result = subprocess.run([sys.executable, TV / "build_report.py", tmp_path, "--check"],
                            capture_output=True, text=True)
    assert result.returncode
    assert "episodes.json" in result.stderr and "character_map.json" in result.stderr
