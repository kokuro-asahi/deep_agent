"""Offline regression checks for full-book extraction and unchanged PDF/source delivery.

Can run directly with unittest; no application server, database, or model is needed.
"""

import copy
from contextlib import redirect_stdout
import io
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skills" / "小说改编开发助手" / "scripts"
sys.path.insert(0, str(SCRIPTS))
from merge_chunks import merge
from validate_final import validate_workspace


def save(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


class NovelAdaptationTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="novel-adaptation-test-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.quote = "命运的齿轮转动了，但这句话是原著。"
        self.source = self.root / "原文.txt"
        body = ("林舟返回故乡查明父亲失踪的原因。" + self.quote + "\n") * 500
        self.source.write_text("\ufeff序章\r\n" + body + "\r\n第一章 归乡\r\n" + body + "\r\n番外\r\n" + body, encoding="utf-8")
        self.chunks = self.root / "chunks"
        self.run_script("split_novel.py", self.source, self.chunks)
        self.manifest = json.loads((self.chunks / "split_manifest.json").read_text())
        self.mapping = {}
        for index, entry in enumerate(self.manifest["chunks"], 1):
            path = self.root / f"task-{index}.json"
            save(path, {
                "points": [{"chapter": "序章" if index == 1 else "番外", "text": f"林舟在第{index}次调查中取得线索，决定继续寻找失踪的父亲。"}],
                "scenes": [{"name": f"雨夜重逢{index}", "chapter": "番外", "dimension": "情感冲击力", "emotion_type": "震撼/反转", "quote": self.quote, "description": f"第{index}次重逢中，林舟得知账册被人隐瞒。", "why_classic": "人物关系发生逆转。"}],
            })
            self.mapping[entry["file"]] = str(path)
        self.map_path = self.root / "extractions.json"
        save(self.map_path, dict(reversed(list(self.mapping.items()))))
        with redirect_stdout(io.StringIO()):
            merge(self.chunks, self.map_path, self.root)
        self.points = json.loads((self.root / "情节点_raw.json").read_text())["points"]
        self.scenes = json.loads((self.root / "名场面_raw.json").read_text())["scenes"]
        self.data = self.report()
        self.write_report()

    def run_script(self, script, *args, success=True):
        result = subprocess.run([sys.executable, str(SCRIPTS / script), *map(str, args)], capture_output=True, text=True)
        if success:
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        else:
            self.assertNotEqual(result.returncode, 0)
        return result

    @unittest.skipUnless(importlib.util.find_spec("docx"), "Word library unavailable")
    def test_docx_fallback(self):
        from docx import Document
        self.run_script("check_runtime.py", "docx")
        doc = Document()
        source = self.root / "原文.docx"
        output = self.root / "提取.txt"
        doc.save(source)
        self.run_script("extract_docx.py", source, output, success=False)
        self.assertFalse(output.exists())
        doc.add_paragraph("第一章")
        doc.add_table(1, 1).cell(0, 0).text = "线索"
        doc.add_paragraph("尾声")
        doc.save(source)
        self.run_script("extract_docx.py", source, output)
        self.assertEqual(output.read_text(), "第一章\n线索\n尾声")
        self.run_script("extract_docx.py", source, output, success=False)

    @unittest.skipUnless(importlib.util.find_spec("PIL") and importlib.util.find_spec("reportlab"), "Graphics libraries unavailable")
    def test_scene_preview(self):
        from PIL import Image
        self.run_script("check_runtime.py", "core")
        source = self.root / "key_scenes.json"
        output = self.root / "分类预览.png"
        self.run_script("generate_scene_type_chart.py", source, output)
        with Image.open(output) as image:
            self.assertEqual(image.format, "PNG")
            image.verify()
        save(source, {"scenes": []})
        self.run_script("generate_scene_type_chart.py", source, self.root / "empty.png")
        self.assertFalse((self.root / "empty.png").exists())

    def report(self):
        return {
            "user_intent": {"novel_file": str(self.source), "book_title": "归乡", "author": None, "target_format": "series", "volume_plan": "12集，每集45分钟", "manual_reviews_file": None, "manual_reviews_text": None},
            "overview": {
                "basic_info": {"title": "归乡", "author": None, "word_count": "约5万字", "chapter_count": 3, "synopsis": ("林舟返回故乡，试图查明父亲失踪的原因，却发现陈川一直在暗中保护证人。" * 10)[:260]},
                "story_arcs": [{"stage": f"阶段{i}", "title": "重返故乡", "summary": "林舟查找账册线索，决定与陈川合作。"} for i in range(1, 5)],
                "full_synopsis": "林舟归乡调查，与陈川共同寻找失踪的父亲。" * 65,
                "characters": [{"name": "林舟", "role": "调查者", "faction": "调查方", "bio": "林舟因父亲失踪回乡，最终理解了父亲的选择。"}, {"name": "陈川", "role": "保护证人", "faction": "证人方", "bio": "陈川隐藏账册，却在最后帮助林舟找到证人。"}],
                "relations": [{"from": "林舟", "to": "陈川", "pair": "林舟 — 陈川", "short_label": "相互猜疑→合作", "relation_type": "ally", "trajectory": "两人从互相猜疑到归还账册后合作寻找真相。"}],
                "section_takeaway": "调查与父子关系共同推进故事，改编需要保留两条线的关联。",
            },
            "adaptation": {
                "genre_tags": "悬疑 · 家庭", "recommended_volume": "12集，每集45分钟", "cover_positioning": "围绕归乡调查展开的家庭悬疑故事，以父子关系和证人保护构成双线看点。",
                "executive_verdict": {
                    "level": "conditional", "badge": "有条件推荐开发", "sub_tag": "先验证双线改编", "one_liner": "建议先试写前三集，验证调查线与父子线能否形成连续推进。预算和版权价格尚未确定，投资判断以进一步核实为前提。",
                    "scorecard": [{"dim": dim, "status": "需做验证", "light": "amber", "desc": "文本提供改编基础，具体开发条件仍待试写和预算核实。"} for dim in ("故事与结构", "形态适配度", "市场与过审", "投入产出比")],
                    "left_title": "主要开发价值", "left_items": [{"head": "父子关系", "detail": "调查过程持续改变对父亲的理解。"}, {"head": "信任变化", "detail": "陈川的选择带来关键转折。"}],
                    "right_title": "风险与开发前提", "right_items": [{"head": "信息重复", "detail": "合并重复调查，保留必要的证据链。"}, {"head": "预算待估", "detail": "场景与版权条件尚需核实。"}],
                    "actions_title": "下一步动作", "actions": [{"tag": tag, "detail": "围绕账册线索形成可核验的开发材料。"} for tag in ("试写前三集", "核实版权", "估算制作成本")],
                },
                "diagnostics": [{"dimension": dim, "content": "以林舟寻找证人的具体事件为依据，保留因果关联。"} for dim in ("类型与卖点", "受众与破圈", "核心矛盾", "人物驱动力", "必须守住的底线", "制作与尺度难点")],
                "comparables": [],
                "adaptation_cuts": [{"action": action, "detail": "保留账册与父亲失踪的联系。", "reason": "避免删减后调查动机中断。"} for action in ("必须保住", "适度调整", "大刀删减", "原创补齐")],
                "structure": {"name": "调查与亲情双线", "reason": "每次调查都改变林舟对父亲的理解。", "stages": [{"stage_label": f"阶段{i}", "range": f"EP{(i-1)*4+1:02}–{i*4:02}", "title": "寻找真相", "summary": "林舟取得线索后重新判断陈川的立场。"} for i in range(1, 4)], "rhythm_table": [{"range": f"EP{(i-1)*3+1:02}–{i*3:02}", "unit_title": "调查推进", "summary": "线索带来新的信任问题。"} for i in range(1, 5)], "full_episode_outline": [{"ep": f"EP{i:02}", "title": "调查", "summary": f"第{i}集林舟追查证人，修正对陈川的判断。", "hook": "账册为何被藏起来？"} for i in range(1, 13)]},
                "section_takeaway": "先用试写验证双线推进；本离线样例没有外部对标，实际开发需补充核实。",
            },
            "public_opinion": {"has_public_feedback": True, "summary_line": "测试用导入样本，不代表公开市场。", "source_overview": [{"platform": "用户导入", "sample": "3条样本", "note": "仅代表提供的样本", "source": "/workspace/reviews.md"}], "sentiment_ratio": None, "tags": [{"label": "亲情有力", "sentiment": "positive", "tier": 1}], "topics": [{"focus": "父子关系", "summary": "反馈关注人物选择。", "quote": "调查背后的亲情让人印象深刻。", "source": "/workspace/reviews.md"}], "adaptation_actions": [{"action": "必须保住", "feedback": "父子关系", "plan": "保留调查中的情感变化。"}], "section_takeaway": "用户提供样本只能支持有限的定性判断。"},
            "plot_points": {"segments": [{"name": "调查归乡", "chapter_range": "序章–番外", "summary": "林舟通过调查重新理解父亲。", "rating": "保留", "reason": "每条事件连接到下一步调查。", "points": self.points}], "section_takeaway": "保留线索和人物选择，压缩重复信息。"},
            "key_scenes": {"scenes": [{**scene, "must_keep": True, "shoot_tip": "先拍交还账册的手，再切到人物反应。"} for scene in self.scenes], "section_takeaway": "场面应保留人物选择的变化。"},
        }

    def write_report(self):
        for name, value in self.data.items():
            save(self.root / f"{name}.json", value)

    def test_merge_reports_all_invalid_json_files(self):
        bad = list(self.mapping.values())[:2]
        self.assertEqual(len(bad), 2)
        for path in bad:
            Path(path).write_text('{"points": [{"text": "未转义"信念"文本"}]}', encoding="utf-8")
        result = self.run_script("workflow.py", "merge", self.root, success=False)
        for path in bad:
            self.assertIn(path, result.stderr)
        self.assertIn("line 1 column", result.stderr)

    def test_span_quote_style_keeps_source_and_rejects_ambiguity(self):
        from merge_chunks import resolve_quotes
        source = '他说“回家”，转身离开。'
        errors = []
        span = {"quote_span": ["他说「回家」", "离开。"]}
        scenes = [span.copy()]
        resolve_quotes(scenes, source, "chunk", errors)
        self.assertFalse(errors)
        self.assertEqual(scenes, [{"quote": source}])
        resolve_quotes([span], '他说"回家"' + source, "chunk", errors)
        self.assertIn("不唯一", errors[0])

    def test_synopsis_tolerance_and_batch_errors(self):
        for size in (159, 160, 250, 300, 353, 420, 421):
            self.data["overview"]["basic_info"]["synopsis"] = "文" * size
            self.write_report()
            errors, warnings = validate_workspace(self.root)
            self.assertEqual(bool(errors), not 160 <= size <= 420, (size, errors))
            self.assertEqual(bool(warnings), size in (160, 353, 420))
        self.data["adaptation"]["structure"]["full_episode_outline"][10]["hook"] = ""
        self.write_report()
        result = self.run_script("workflow.py", "deliver", self.root, success=False)
        self.assertIn("421", result.stderr)
        self.assertIn("outline[10].hook", result.stderr)

    def test_automatic_batch_size_for_split_and_resume(self):
        project = self.root / "new"
        project.mkdir()
        save(project / "user_intent.json", self.data["user_intent"])
        self.source.write_text("".join(f"第{i}章 归乡\n" + "春雨。" * 5000 + "\n" for i in range(1, 12)))
        state = project / "workflow_state.json"
        with patch.dict(os.environ, SUBAGENT_CONCURRENCY="32"):
            self.run_script("workflow.py", "split", project)
            self.assertEqual(len(json.loads(state.read_text())["next_batch"]), 11)
            self.run_script("workflow.py", "status", "--batch-size", "2", project)
            self.assertEqual(len(json.loads(state.read_text())["next_batch"]), 2)
        with patch.dict(os.environ, SUBAGENT_CONCURRENCY="6"):
            self.run_script("workflow.py", "status", project)
            self.assertEqual(len(json.loads(state.read_text())["next_batch"]), 6)

    def test_resume_excludes_verified_chunks_and_checks_source(self):
        self.run_script("workflow.py", "status", self.root)
        state = self.root / "workflow_state.json"
        self.assertEqual(json.loads(state.read_text())["pending"], [])
        digest = (self.root / "analysis_digest.md").read_text()
        self.assertIn(self.points[0]["text"], digest)
        self.assertIn(self.scenes[-1]["source_id"], digest)
        self.assertNotIn(self.quote, digest)
        bad, missing = list(self.mapping.values())[:2]
        data = json.loads(Path(bad).read_text())
        data["scenes"][0]["quote"] = "原文没有这句"
        save(Path(bad), data)
        Path(missing).unlink()
        self.run_script("workflow.py", "status", self.root)
        self.assertEqual(json.loads(state.read_text())["pending"], ["chunk_002"])
        self.run_script("workflow.py", "merge", self.root, success=False)
        self.source.write_text("另一份原文")
        self.run_script("workflow.py", "status", self.root, success=False)

    def test_task_per_chunk(self):
        self.run_script("workflow.py", "split", self.root)
        paths = sorted((self.root / "tasks").glob("*.json"))
        self.assertEqual(len(paths), len(self.mapping))
        for path in paths:
            task = json.loads(path.read_text())
            self.assertEqual(task["inputs"][0]["path"], str(self.chunks / (path.stem + ".txt")))
            self.assertEqual([o["path"] for o in task["outputs"]], [path.name])
            self.assertEqual(set(task["outputs"][0]), {"id", "path", "acceptance"})

    def test_scene_limit_before_expansion(self):
        from preparation import expand_analysis
        scenes = [{"source_id": str(i)} for i in range(19)]
        save(self.root / "名场面_raw.json", {"scenes": scenes})
        save(self.root / "情节点_raw.json", {"points": [{}]})
        draft = {"segments": [{"end": 1}], "scenes": [dict(s, must_keep=True) for s in scenes]}
        save(self.root / "analysis.json", draft)
        with self.assertRaisesRegex(ValueError, "19 场.*select_novel_scenes"):
            expand_analysis(self.root)
        self.assertEqual(json.loads((self.root / "analysis.json").read_text()), draft)

    def test_compact_draft_roundtrip_and_resume(self):
        from preparation import expand_analysis
        for name in ("overview", "adaptation", "public_opinion", "plot_points", "key_scenes"):
            (self.root / (name + ".json")).unlink()
        self.run_script("workflow.py", "merge", self.root)
        for name in ("overview", "adaptation", "public_opinion"):
            skeleton = json.loads((self.root / (name + ".json")).read_text())
            self.assertIn("section_takeaway", skeleton)
        draft = self.root / "analysis.json"
        data = json.loads(draft.read_text())
        data["plot_takeaway"] = self.data["plot_points"]["section_takeaway"]
        data["scene_takeaway"] = self.data["key_scenes"]["section_takeaway"]
        segment = self.data["plot_points"]["segments"][0]
        data["segments"][0].update({k: v for k, v in segment.items() if k != "points"})
        for note, scene in zip(data["scenes"], self.data["key_scenes"]["scenes"]):
            note.update(must_keep=scene["must_keep"], shoot_tip=scene["shoot_tip"])
        save(draft, data)
        self.run_script("workflow.py", "merge", self.root)
        self.assertEqual(json.loads(draft.read_text()), data)
        expanded = expand_analysis(self.root)
        for name, chapter in expanded.items():
            self.assertEqual(chapter, self.data[name])
        for name in ("overview", "adaptation", "public_opinion"):
            save(self.root / (name + ".json"), self.data[name])
        if importlib.util.find_spec("reportlab") and importlib.util.find_spec("PIL"):
            self.run_script("workflow.py", "deliver", self.root)
            self.assertEqual(len(json.loads((self.root / "delivery_manifest.json").read_text())["files"]), 3)
            for name, chapter in expanded.items():
                self.assertEqual(json.loads((self.root / (name + ".json")).read_text()), chapter)
        data["segments"][0]["end"] = 0
        save(draft, data)
        self.run_script("workflow.py", "deliver", self.root, success=False)
        data["segments"][0]["end"] = len(self.points)
        data["scenes"][0]["source_id"] = "wrong"
        save(draft, data)
        with self.assertRaisesRegex(ValueError, "source_id|顺序"):
            expand_analysis(self.root)

    def test_workflow_merge_legacy_and_directory(self):
        raw = {p: p.read_bytes() for p in self.root.glob("*_raw.json")}
        self.assertEqual(len(raw), 2)
        for mapped in (True, False):
            if not mapped:
                self.map_path.unlink()
            self.run_script("workflow.py", "split", self.root)
            if not mapped:
                for name, path in self.mapping.items():
                    target = self.root / "extractions" / Path(name).with_suffix(".json")
                    target.write_bytes(Path(path).read_bytes())
            for path in raw:
                path.unlink()
            self.run_script("workflow.py", "merge", self.root)
            self.assertEqual({p: p.read_bytes() for p in raw}, raw)

    def test_workflow_web_and_failed_delivery(self):
        self.data["user_intent"]["execution_profile"] = "web"
        self.write_report()
        self.run_script("workflow.py", "split", self.root)
        manifest = self.root / "web-chunks" / "split_manifest.json"
        self.assertEqual(json.loads(manifest.read_text())["execution_profile"], "web")
        delivery = self.root / "delivery_manifest.json"
        save(delivery, {"version": 1, "files": []})
        (self.root / "overview.json").unlink()
        self.run_script("workflow.py", "deliver", self.root, success=False)
        self.assertFalse(delivery.exists())
        self.assertFalse((self.root / "交付").exists())

    def test_cross_chunk_review_is_advisory(self):
        from merge_chunks import review_index
        rows = [{"source_id": f"chunk_{i:03d}:p0001", "chapter": "第一章", "text": text}
                for i, text in enumerate(("回 乡", "回乡", "再访"), 1)]
        before = copy.deepcopy(rows)
        self.assertEqual(review_index(rows, []), [
            "跨块章节 第一章 chunk_001:p0001 chunk_002:p0001 chunk_003:p0001",
            "跨块同文 chunk_001:p0001 chunk_002:p0001"])
        self.assertEqual(rows, before)

    def test_rehashed_chunk_cannot_bypass_book_check(self):
        import hashlib
        entry = self.manifest["chunks"][0]
        path = self.chunks / entry["file"]
        raw = path.read_bytes().replace("林".encode(), "李".encode(), 1)
        path.write_bytes(raw)
        entry["sha256"] = hashlib.sha256(raw).hexdigest()
        save(self.chunks / "split_manifest.json", self.manifest)
        with self.assertRaisesRegex(ValueError, "全文 SHA-256"):
            merge(self.chunks, self.map_path, self.root)

    def test_split_is_lossless_and_resume_checks_fingerprint(self):
        normalized = self.source.read_text(encoding="utf-8-sig")
        actual = "".join((self.chunks / entry["file"]).read_text() for entry in self.manifest["chunks"])
        self.assertEqual(actual, normalized)
        self.assertGreater(len(self.manifest["chunks"]), 1)
        self.run_script("split_novel.py", self.source, self.chunks)
        self.source.write_text("另一部小说", encoding="utf-8")
        self.run_script("split_novel.py", self.source, self.chunks, success=False)

    def test_resume_legacy_default_preserves_large_chunk(self):
        import hashlib
        source = "文" * 31000
        self.source.write_text(source)
        digest = hashlib.sha256(source.encode()).hexdigest()
        entry = self.manifest["chunks"][0]
        entry.update(start_char=0, end_char=len(source), char_count=len(source), sha256=digest)
        self.manifest.update(source_sha256=digest, total_chars=len(source), chunks=[entry],
                             chunk_count=1, split_params={"target": 30000, "min": 18000, "max": 39000})
        legacy = self.root / "legacy"
        legacy.mkdir()
        (legacy / entry["file"]).write_text(source)
        save(legacy / "split_manifest.json", self.manifest)
        self.run_script("split_novel.py", self.source, legacy)
        self.assertEqual((legacy / entry["file"]).read_text(), source)
        (legacy / entry["file"]).write_text("改" * len(source))
        self.run_script("split_novel.py", self.source, legacy, success=False)

    def test_directory_and_quote_span(self):
        self.source.write_text("序章\n雨停了。她拿起账本，翻到最后一页。\n窗外传来钟声。", encoding="utf-8")
        self.chunks = self.root / "unique-chunks"
        self.run_script("split_novel.py", self.source, self.chunks)
        directory = self.root / "extractions"
        directory.mkdir()
        first = directory / "chunk_001.json"
        value = json.loads(Path(self.mapping["chunk_001.txt"]).read_text())
        scene = value["scenes"][0]
        del scene["quote"]
        source = (self.chunks / "chunk_001.txt").read_text()
        scene["quote_span"] = ["雨停了。", "传来钟声。"]
        save(first, value)
        self.run_script("validate_chunks.py", self.chunks, directory)
        self.run_script("merge_chunks.py", self.chunks, directory, "--output", self.root)
        result = json.loads((self.root / "名场面_raw.json").read_text())["scenes"][0]
        self.assertEqual(result["quote"], source.strip().split("\n", 1)[1])
        self.assertNotIn("quote_span", result)
        self.assertEqual(json.loads(first.read_text()), value)
        first.unlink()
        self.run_script("validate_chunks.py", self.chunks, directory, success=False)

    def test_quote_span_warns_on_ambiguous_missing_and_reversed(self):
        path = Path(self.mapping["chunk_001.txt"])
        value = json.loads(path.read_text())
        scene = value["scenes"][0]
        del scene["quote"]
        source = (self.chunks / "chunk_001.txt").read_text()
        for span, reason in [(["序章", self.quote], "不唯一"), (["序章", "此处没有"], "未找到"),
                             ([source[1:43], "序"], "顺序错误")]:
            scene["quote_span"] = span
            save(path, value)
            result = self.run_script("workflow.py", "merge", self.root)
            self.assertIn(reason, result.stderr)
            self.assertIn("[WARN]", result.stderr)
            self.assertNotIn("chunk_001:s", (self.root / "analysis_digest.md").read_text())
            self.assertIn("chunk_001:p", (self.root / "analysis_digest.md").read_text())

    def test_merge_requires_every_chunk_and_verbatim_quotes(self):
        self.assertEqual(self.points[0]["source_id"], "chunk_001:p0001")
        first = next(iter(self.mapping))
        save(self.map_path, {key: value for key, value in self.mapping.items() if key != first})
        with self.assertRaisesRegex(ValueError, "缺失"):
            merge(self.chunks, self.map_path, self.root)
        save(self.map_path, self.mapping)
        path = Path(self.mapping[first])
        value = json.loads(path.read_text())
        value["scenes"][0]["quote"] = "原著没有说过的话"
        save(path, value)
        result = self.run_script("workflow.py", "merge", self.root)
        self.assertIn("quote", result.stderr)
        scenes = json.loads((self.root / "名场面_raw.json").read_text())["scenes"]
        self.assertEqual(scenes, self.scenes[1:])
        self.assertEqual(json.loads((self.root / "情节点_raw.json").read_text())["points"], self.points)

    def test_normalized_quote_restores_exact_source(self):
        from merge_chunks import resolve_quotes
        source = '他说：“先走!”\n你呢?'
        scenes = [{"quote_span": ["他说:「先走！」", "你呢？"]}, {"quote": '他说:"先走！" 你呢？'}]
        errors = []
        resolve_quotes(scenes, source, "chunk", errors)
        self.assertEqual(errors, [])
        self.assertEqual(scenes, [{"quote": source}] * 2)

    def web_extractions(self):
        chunks = self.root / "web-chunks"
        self.run_script("split_novel.py", self.source, chunks, "--profile", "web")
        manifest = json.loads((chunks / "split_manifest.json").read_text())
        template = json.loads(Path(next(iter(self.mapping.values()))).read_text())
        mapping = {}
        for index, item in enumerate(manifest["chunks"], 1):
            path = self.root / f"web-task-{index}.json"
            save(path, copy.deepcopy(template))
            mapping[item["file"]] = str(path)
        results = self.root / "web-extractions.json"
        save(results, mapping)
        return chunks, results, mapping

    def test_web_profiles_limit_size_without_changing_default_or_losing_text(self):
        normal_sizes = [entry["char_count"] for entry in self.manifest["chunks"]]
        self.assertLessEqual(max(normal_sizes), 20_000)
        normalized = self.source.read_text(encoding="utf-8-sig")
        for profile, limit in (("web", 25_000), ("web-recovery", 5_000)):
            directory = self.root / profile
            self.run_script("split_novel.py", self.source, directory, "--profile", profile)
            manifest = json.loads((directory / "split_manifest.json").read_text())
            self.assertEqual(manifest["execution_profile"], profile)
            self.assertTrue(all(0 < entry["char_count"] <= limit for entry in manifest["chunks"]))
            self.assertEqual("".join((directory / entry["file"]).read_text() for entry in manifest["chunks"]), normalized)
            self.run_script("split_novel.py", self.source, directory, "--profile", profile)
            self.run_script("split_novel.py", self.source, directory, success=False)

    def test_chunk_validator_only_requires_points_and_scenes(self):
        self.run_script("validate_chunks.py", self.chunks)

    def test_quote_omission_needs_both_web_profile_and_explicit_reason(self):
        first_path = Path(next(iter(self.mapping.values())))
        value = json.loads(first_path.read_text())
        value["scenes"][0].update(quote="", quote_omitted_reason="data_inspection_failed")
        save(first_path, value)
        self.run_script("validate_chunks.py", self.chunks, self.map_path, success=False)
        chunks, results, mapping = self.web_extractions()
        self.run_script("validate_chunks.py", chunks, results)
        path = Path(next(iter(mapping.values())))
        value = json.loads(path.read_text())
        for bad_quote, reason in (("", None), (None, "data_inspection_failed"), (" ", "data_inspection_failed"), ("", "unknown")):
            with self.subTest(quote=bad_quote, reason=reason):
                scene = value["scenes"][0]
                scene["quote"] = bad_quote
                scene["quote_omitted_reason"] = reason
                save(path, value)
                self.run_script("validate_chunks.py", chunks, results, success=False)

    def test_web_still_checks_nonempty_quotes_against_original(self):
        chunks, results, mapping = self.web_extractions()
        path = Path(next(iter(mapping.values())))
        value = json.loads(path.read_text())
        value["scenes"][0]["quote"] = "这段引文不在原文中"
        save(path, value)
        self.run_script("validate_chunks.py", chunks, results, success=False)

    def test_web_omitted_quote_survives_merge_final_validation_and_delivery(self):
        chunks, results, mapping = self.web_extractions()
        path = Path(next(iter(mapping.values())))
        value = json.loads(path.read_text())
        value["scenes"][0].update(quote="", quote_omitted_reason="data_inspection_failed")
        save(path, value)
        self.run_script("validate_chunks.py", chunks, results)
        self.run_script("merge_chunks.py", chunks, results, "--output", self.root)
        self.points = json.loads((self.root / "情节点_raw.json").read_text())["points"]
        self.scenes = json.loads((self.root / "名场面_raw.json").read_text())["scenes"]
        self.data = self.report()
        self.data["user_intent"]["execution_profile"] = "web"
        self.write_report()
        errors, warnings = validate_workspace(self.root)
        self.assertEqual(errors, [])
        self.assertTrue(any("省略引文" in message for message in warnings))
        output = self.root / "web-delivery"
        self.run_script("export_ai_sources.py", self.root, "--output", output)
        self.assertIn("非逐字摘录", (output / "原著名场面完整摘录.md").read_text())
        saved = json.loads((self.root / "key_scenes.json").read_text())["scenes"][0]
        self.assertEqual(saved["quote"], "")
        self.assertEqual(saved["quote_omitted_reason"], "data_inspection_failed")
        if importlib.util.find_spec("reportlab") and importlib.util.find_spec("pypdf"):
            from pypdf import PdfReader
            pdf = self.root / "web-report.pdf"
            self.run_script("generate_pdf_report.py", self.root, "--output", pdf)
            rendered = "".join("".join(page.extract_text().split()) for page in PdfReader(pdf).pages)
            self.assertIn("原著名场面清单", rendered)
            self.assertIn("引文因上游内容检查省略", rendered)
        self.data["user_intent"].pop("execution_profile")
        self.write_report()
        self.assertTrue(validate_workspace(self.root)[0])

    def test_valid_reports_allow_real_quotes_and_all_target_formats(self):
        for target in ("movie", "series", "short_drama"):
            with self.subTest(target=target):
                self.data["user_intent"]["target_format"] = target
                self.write_report()
                self.assertEqual(validate_workspace(self.root)[0], [])

    def test_counted_sample_percentages_are_accepted(self):
        self.data["public_opinion"].update(sentiment_ratio={"positive": 40, "neutral": 20, "negative": 40}, sample_size=10, methodology="去重后逐条标注情感，每条评论只计一次。")
        self.write_report()
        self.assertEqual(validate_workspace(self.root)[0], [])

    def test_invalid_nested_data_is_rejected_without_crashing(self):
        original = copy.deepcopy(self.data)
        for name, field, value in (("overview", "characters", [{}]), ("adaptation", "executive_verdict", []), ("key_scenes", "scenes", [{"dimension": []}]), ("plot_points", "segments", [{}])):
            with self.subTest(name=name):
                self.data = copy.deepcopy(original)
                self.data[name][field] = value
                self.write_report()
                self.assertTrue(validate_workspace(self.root)[0])

    def test_tag_errors_group_by_field_and_keep_original_indices(self):
        tags = [{"label": str(i), "sentiment": "positive", "weight": 0.2} for i in range(5)]
        self.data["public_opinion"]["tags"] = tags
        self.write_report()
        errors, _ = validate_workspace(self.root)
        self.assertEqual(len(errors), 1)
        self.assertIn("5 项的 tier", errors[0])
        self.assertIn("weight", errors[0])
        tags[0] = None
        tags[4].update(sentiment="bad", tier=True)
        self.write_report()
        errors, _ = validate_workspace(self.root)
        self.assertTrue(any("sentiment 无效（下标 4）" in e for e in errors))
        self.assertTrue(any("tier 无效（下标 1, 2, 3, 4）" in e for e in errors))

    def test_concurrent_delivery_preserves_manifest(self):
        import fcntl
        from workflow import deliver
        manifest = self.root / "delivery_manifest.json"
        save(manifest, {"version": 1})
        with (self.root / ".deliver.lock").open("a") as lock, redirect_stdout(io.StringIO()) as output:
            fcntl.flock(lock, fcntl.LOCK_EX)
            deliver(self.root, "测试")
        self.assertIn("[SKIP]", output.getvalue())
        self.assertTrue(manifest.exists())

    def test_no_scenes_and_no_feedback_have_valid_compact_fallbacks(self):
        save(self.root / "名场面_raw.json", {"scenes": [], "total": 0})
        self.data["key_scenes"]["scenes"] = []
        self.data["public_opinion"].update(has_public_feedback=False, source_overview=[], tags=[], topics=[], adaptation_actions=[], sentiment_ratio=None)
        self.write_report()
        self.assertEqual(validate_workspace(self.root)[0], [])
        if importlib.util.find_spec("reportlab") and importlib.util.find_spec("pypdf"):
            from pypdf import PdfReader
            path = self.root / "无样本报告.pdf"
            self.run_script("generate_pdf_report.py", self.root, "--output", path)
            self.assertIn("无公开口碑声明", "\n".join(page.extract_text() for page in PdfReader(path).pages))

    def test_missing_facts_and_unsupported_percentages_fail(self):
        self.data["plot_points"]["segments"][0]["points"] = []
        self.data["public_opinion"]["sentiment_ratio"] = {"positive": 40, "neutral": 20, "negative": 40}
        self.write_report()
        errors = validate_workspace(self.root)[0]
        self.assertTrue(any("终稿与全量提取不一致" in error for error in errors))
        self.assertTrue(any("sample_size" in error for error in errors))

    def test_export_only_two_complete_lists_preserves_working_data(self):
        output = self.root / "交付"
        self.run_script("export_ai_sources.py", self.root, "--output", output)
        self.assertEqual({p.name for p in output.iterdir()}, {"全书情节点完整清单.md", "原著名场面完整摘录.md"})
        for name, value in self.data.items():
            self.assertEqual(json.loads((self.root / f"{name}.json").read_text()), value)
        points = (output / "全书情节点完整清单.md").read_text()
        scenes = (output / "原著名场面完整摘录.md").read_text()
        self.assertIn("调查归乡", points)
        for item in self.points:
            self.assertIn(item["text"], points)
        for item in self.scenes:
            for field in ("name", "description", "quote", "why_classic"):
                self.assertIn(item[field], scenes)

    @unittest.skipUnless(importlib.util.find_spec("reportlab") and importlib.util.find_spec("pypdf"), "PDF libraries unavailable")
    def test_pdf_keeps_cover_toc_verdict_five_chapters_and_actual_content(self):
        from pypdf import PdfReader

        basic = self.data["overview"]["basic_info"]
        basic["synopsis"] = (basic["synopsis"] * 2)[:353]
        self.write_report()
        output = self.root / "交付"
        output.mkdir()
        pdf = output / "《归乡》影视化改编开发评估报告.pdf"
        self.run_script("generate_pdf_report.py", self.root, "--output", pdf)
        self.run_script("export_ai_sources.py", self.root, "--output", output)
        self.assertEqual({p.name for p in output.iterdir()}, {pdf.name, "全书情节点完整清单.md", "原著名场面完整摘录.md"})
        reader = PdfReader(pdf)
        texts = [page.extract_text() for page in reader.pages]
        markdown = {p: p.read_bytes() for p in output.glob("*.md")}
        for path in [pdf, *markdown]:
            path.unlink()
        self.run_script("workflow.py", "deliver", self.root)
        published = json.loads((self.root / "delivery_manifest.json").read_text())
        self.assertEqual(published["version"], 1)
        self.assertCountEqual(published["files"], [{"path": str(p)} for p in [pdf, *markdown]])
        self.assertEqual({p: p.read_bytes() for p in markdown}, markdown)
        self.assertEqual([page.extract_text() for page in PdfReader(pdf).pages], texts)
        self.assertIn("影视化改编开发评估报告", texts[0])
        self.assertIn("CONTENTS", texts[1])
        self.assertIn("全篇总评估结论", texts[2])
        full_text = "\n".join(texts)
        self.assertIn("不计算声量比例", full_text)
        for heading in ("小说信息总览", "原著诊断与改编策略", "受众反馈分析", "全书情节点地图", "原著名场面清单", "调查归乡", "雨夜重逢1"):
            self.assertIn(heading, full_text)
        for page in reader.pages:
            self.assertAlmostEqual(float(page.mediabox.width), 595.2756, places=2)
            self.assertAlmostEqual(float(page.mediabox.height), 841.8898, places=2)


if __name__ == "__main__":
    unittest.main()
