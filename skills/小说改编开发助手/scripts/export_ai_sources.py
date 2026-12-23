#!/usr/bin/env python3
"""Export full companion .md and .json source files alongside the concise decision-grade PDF."""

from __future__ import annotations

import argparse
import json
import shutil
from pathlib import Path
from typing import Any


def _load_json(path: Path) -> Any:
    if not path.is_file():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def export_sources(work_dir: Path, out_dir: Path) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    raw_dir = out_dir / "json"
    raw_dir.mkdir(parents=True, exist_ok=True)

    exported: list[Path] = []
    for name in ("user_intent.json", "overview.json", "adaptation.json", "public_opinion.json", "plot_points.json", "key_scenes.json"):
        src = work_dir / name
        if src.is_file():
            dst = raw_dir / name
            shutil.copyfile(src, dst)
            exported.append(dst)

    ov = _load_json(work_dir / "overview.json")
    ad = _load_json(work_dir / "adaptation.json")
    po = _load_json(work_dir / "public_opinion.json")
    pp = _load_json(work_dir / "plot_points.json")
    ks = _load_json(work_dir / "key_scenes.json")

    title = ov.get("basic_info", {}).get("title", "未命名小说")

    # 1. 01_小说信息总览与完整梗概.md
    lines = [f"# 《{title}》小说信息总览与完整梗概\n"]
    bi = ov.get("basic_info", {})
    lines.append(f"- **原著作者**：{bi.get('author') or '未注明'}")
    lines.append(f"- **原著体量**：{bi.get('word_count', '未知')}（共 {bi.get('chapter_count', '未知')} 章）")
    lines.append(f"- **影视类型标签**：{ad.get('genre_tags') or bi.get('genre_tags', '未注明')}\n")
    lines.append("## 故事概述（300字版）\n")
    lines.append(f"{bi.get('synopsis', '')}\n")
    if ov.get("full_synopsis"):
        lines.append("## 完整主线故事梗概（1500字底料）\n")
        lines.append(f"{ov.get('full_synopsis')}\n")
    lines.append("## 主要人物小传\n")
    for ch in ov.get("characters", []):
        lines.append(f"### {ch.get('name', '')}（{ch.get('role', '')} ｜ 阵营：{ch.get('faction', '核心人物')}）")
        lines.append(f"{ch.get('bio', '')}\n")
    lines.append("## 核心人物关系演变\n")
    for rel in ov.get("relations", []):
        pair = rel.get("pair") or f"{rel.get('from', '')} — {rel.get('to', '')}"
        lines.append(f"- **{pair}**（{rel.get('short_label', '')}）：{rel.get('trajectory', '')}")
    p1 = out_dir / "01_小说信息总览与完整梗概.md"
    p1.write_text("\n".join(lines).strip() + "\n", encoding="utf-8")
    exported.append(p1)

    # 2. 02_原著诊断与完整分集分序列方案.md
    lines = [f"# 《{title}》原著诊断与改编策略（含完整分集/分序列底料）\n"]
    lines.append(f"## 封面改编定位\n\n{ad.get('cover_positioning', '')}\n")
    ev = ad.get("executive_verdict", {})
    if ev:
        lines.append(f"## 全篇总评估结论：{ev.get('badge', '')}（{ev.get('sub_tag', '')}）\n")
        lines.append(f"{ev.get('one_liner', '')}\n")
        for sc in ev.get("scorecard", []):
            lines.append(f"- **{sc.get('dim', '')}（{sc.get('status', '')}）**：{sc.get('desc', '')}")
        lines.append("")
        if ev.get("left_items"):
            lines.append(f"### {ev.get('left_title', '值钱的底牌')}")
            for it in ev["left_items"]:
                lines.append(f"- **{it.get('head', '')}**：{it.get('detail', '')}")
            lines.append("")
        if ev.get("right_items"):
            lines.append(f"### {ev.get('right_title', '致命硬伤与止损线')}")
            for it in ev["right_items"]:
                lines.append(f"- **{it.get('head', '')}**：{it.get('detail', '')}")
            lines.append("")
        if ev.get("actions"):
            lines.append(f"### {ev.get('actions_title', '立项推进动作')}")
            for idx, it in enumerate(ev["actions"], 1):
                lines.append(f"{idx}. **{it.get('tag', '')}**：{it.get('detail', '')}")
            lines.append("")
    lines.append("## 原著核心诊断\n")
    for d in ad.get("diagnostics", []):
        lines.append(f"- **{d.get('dimension', '')}**：{d.get('content', '')}")
    lines.append("\n## 改编动刀清单（保 · 改 · 删 · 补）\n")
    for c in ad.get("adaptation_cuts", []):
        lines.append(f"- **【{c.get('action', '')}】** {c.get('detail', '')}（原因：{c.get('reason', '')}）")
    st = ad.get("structure", {})
    lines.append(f"\n## 叙事结构方案：{st.get('name', '')}\n\n{st.get('reason', '')}\n")
    for ep in st.get("full_episode_outline", []):
        lines.append(f"- **{ep.get('ep', '')} {ep.get('title', '')}**：{ep.get('summary', '')}（看点/钩子：{ep.get('hook', '')}）")
    p2 = out_dir / "02_原著诊断与完整改编方案.md"
    p2.write_text("\n".join(lines).strip() + "\n", encoding="utf-8")
    exported.append(p2)

    # 3. 03_全书情节点完整清单.md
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
    p3 = out_dir / "03_全书情节点完整清单.md"
    p3.write_text("\n".join(lines).strip() + "\n", encoding="utf-8")
    exported.append(p3)

    # 4. 04_原著名场面完整摘录.md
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
    p4 = out_dir / "04_原著名场面完整摘录.md"
    p4.write_text("\n".join(lines).strip() + "\n", encoding="utf-8")
    exported.append(p4)

    return exported


def main() -> int:
    parser = argparse.ArgumentParser(description="Export companion .md and .json source files")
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
