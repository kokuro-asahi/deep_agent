#!/usr/bin/env python3
"""Export the two companion Markdown files for the PDF."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any


def _load_json(path: Path) -> Any:
    if not path.is_file():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def export_sources(work_dir: Path, out_dir: Path) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    ov = _load_json(work_dir / "overview.json")
    pp = _load_json(work_dir / "plot_points.json")
    ks = _load_json(work_dir / "key_scenes.json")

    title = ov.get("basic_info", {}).get("title", "未命名小说")

    lines = [f"# 《{title}》全书情节点完整地图\n"]
    for seg in pp.get("segments", []):
        lines.append(f"## {seg.get('name', seg.get('title', ''))}（{seg.get('chapter_range', '')} ｜ 评级：{seg.get('rating', '')}）")
        lines.append(f"{seg.get('summary', '')}\n")
        if seg.get("reason"):
            lines.append(f"改编取舍依据：{seg['reason']}\n")
        for idx, pt in enumerate(seg.get("points", []), 1):
            if isinstance(pt, dict):
                lines.append(f"{idx}. **{pt.get('chapter', '')}** {pt.get('text', pt.get('event', ''))}")
            else:
                lines.append(f"{idx}. {pt}")
        lines.append("")
    for idx, pt in enumerate(pp.get("plot_points", []), 1):
        if isinstance(pt, dict):
            lines.append(f"{idx}. **{pt.get('chapter', '')}** {pt.get('title', '')}：{pt.get('summary', pt.get('event', ''))}")
    points_path = out_dir / "全书情节点完整清单.md"
    points_path.write_text("\n".join(lines).strip() + "\n", encoding="utf-8")

    lines = [f"# 《{title}》原著名场面完整摘录\n"]
    scenes = ks.get("scenes") or ks.get("key_scenes") or []
    for idx, sc in enumerate(scenes, 1):
        lines.append(f"## {idx}. {sc.get('name', sc.get('title', ''))}（{sc.get('chapter', '')} ｜ {sc.get('emotion_type', sc.get('emotion', ''))}）")
        lines.append(f"- **核心事件**：{sc.get('description', sc.get('summary', ''))}")
        if sc.get("why_classic"):
            lines.append(f"- **记忆点**：{sc['why_classic']}")
        if sc.get("shoot_tip") or sc.get("adaptation_tip"):
            lines.append(f"- **影视化拍摄建议**：{sc.get('shoot_tip') or sc.get('adaptation_tip')}")
        excerpt = sc.get("quote", sc.get("excerpt", ""))
        if excerpt:
            lines.append("\n" + "\n".join("> " + line for line in excerpt.splitlines()) + "\n")
        elif sc.get("quote_omitted_reason") == "data_inspection_failed":
            lines.append("\n原文引文因上游内容检查省略；本条仅保留中性客观事件梗概，非逐字摘录。\n")
        lines.append("")
    scenes_path = out_dir / "原著名场面完整摘录.md"
    scenes_path.write_text("\n".join(lines).strip() + "\n", encoding="utf-8")

    return [points_path, scenes_path]


def main() -> int:
    parser = argparse.ArgumentParser(description="Export two companion Markdown files")
    parser.add_argument("work_dir", type=Path)
    parser.add_argument("--output", "-o", type=Path, required=True)
    args = parser.parse_args()
    from validate_final import validate_workspace
    errors, _ = validate_workspace(args.work_dir)
    if errors:
        parser.exit(1, "报告数据不完整：\n" + "\n".join(errors) + "\n")
    files = export_sources(args.work_dir.resolve(), args.output.resolve())
    print(f"已导出 {len(files)} 份配套底料文件至: {args.output.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
