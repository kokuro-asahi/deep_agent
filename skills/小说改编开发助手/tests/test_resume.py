import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from merge_chunks import resolve_quotes
from workflow import run


class ResumeTest(unittest.TestCase):
    def test_source_offsets_and_indices(self):
        source = "他说“回\n家”，然后离开。"
        scenes = [{"quote": '他说"回家"'}, {"quote_span": ["他说「回家」", "离开。"]},
                  {"quote": "不存在"}, {"quote_span": ["失踪", "离开。"]}]
        errors = []
        resolve_quotes(scenes, source, "chunk", errors)
        self.assertEqual(scenes[0]["quote"], "他说“回\n家”")
        self.assertEqual(scenes[1]["quote"], source)
        self.assertIn("scenes[2].quote", errors[0])
        self.assertIn("scenes[3].quote_span", errors[1])
        resolve_quotes([{"quote": "回家"}], source * 2, "chunk", errors)
        self.assertIn("不唯一", errors[-1])

    def test_resume_after_invalid_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "user_intent.json").write_text(json.dumps({"book_title": "测试", "novel_file": "book.txt"}))
            (root / "book.txt").write_text("序章\n" + "原文。\n" * 25000)
            run("split", root, 2)
            state = root / "workflow_state.json"
            self.assertEqual(json.loads(state.read_text())["next_batch"], ["chunk_001", "chunk_002"])
            first = root / "extractions/chunk_001.json"
            first.write_text('\ufeff```json\n{"points":[],"scenes":[]}\n```')
            second = first.with_name("chunk_002.json")
            second.write_text('{"points":')
            run("status", root, 1)
            data = json.loads(state.read_text())
            self.assertEqual(data["verified"], 1)
            self.assertEqual(data["next_batch"], ["chunk_002"])
            self.assertIn("line 1 column", data["issues"]["chunk_002"])
            second.write_text(first.read_text())
            run("status", root, 1)
            data = json.loads(state.read_text())
            self.assertEqual(data["verified"], 2)
            self.assertFalse(data["issues"])
            self.assertNotIn("chunk_001", data["pending"])


if __name__ == "__main__":
    unittest.main()
