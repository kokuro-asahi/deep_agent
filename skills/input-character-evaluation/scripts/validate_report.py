#!/usr/bin/env python3
"""影谱人物评估 V3.0（精简实战版）自动质检脚本。

检查项：
  1. 拦截学术黑话、原书章节/段落索引泄露；
  2. 拦截后台 1.1–1.6 塑造完成度标题误写入正文；
  3. 拦截和稀泥套话；
  4. 校验 V3.0 必备结构：全剧人物完成情况总览（含打分表）、全剧人物关系图、单人档案（含四维得分、坐标卡、四维综合分析、整体修改意见）。
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

JARGON_PATTERNS = [
    r"原书第[一二三四五六七八九十\d]+章",
    r"依据第[一二三四五六七八九十\d]+章",
    r"\bP\d{3,5}\b",
    r"三轴咬合",
    r"戏眼完成度",
    r"楼层量尺",
    r"需求楼层",
    r"关系本体",
    r"实体本体",
    r"自我同构性",
    r"欲望电网",
]

LEAKED_BACKEND_PATTERNS = [
    r"^##\s+.*人物塑造完成度",
    r"^###\s+1\.[1-6]\s+",
]

HEDGING_PATTERNS = [
    r"略有不足",
    r"还有一定提升空间",
    r"总体而言各有优劣",
]


def validate(md_path: Path) -> int:
    text = md_path.read_text(encoding="utf-8")
    errors: list[str] = []

    for pat in JARGON_PATTERNS:
        m = re.search(pat, text)
        if m:
            errors.append(f"[黑话/考纲词泄露] 命中 `{m.group(0)}`")

    for pat in LEAKED_BACKEND_PATTERNS:
        m = re.search(pat, text, re.M)
        if m:
            errors.append(f"[后台模块误输出] 1.1–1.6 仅作后台依据，不得呈现在正文：`{m.group(0)}`")

    for pat in HEDGING_PATTERNS:
        m = re.search(pat, text)
        if m:
            errors.append(f"[和稀泥套话] 命中 `{m.group(0)}`")

    # 必备结构检查
    if "## 全剧人物完成情况总览" not in text:
        errors.append("[缺少模块] 缺少 `## 全剧人物完成情况总览`")
    if not re.search(r"^##\s+全剧人物关系图\s*$", text, re.M):
        errors.append("[缺少模块] 缺少 `## 全剧人物关系图`")
    if "### 人物坐标卡" not in text:
        errors.append("[缺少模块] 缺少 `### 人物坐标卡`")
    if "### 四维综合分析" not in text:
        errors.append("[缺少模块] 缺少 `### 四维综合分析`")
    if "### 整体修改意见" not in text:
        errors.append("[缺少模块] 缺少 `### 整体修改意见`")
    if "**四维得分**" not in text:
        errors.append("[缺少打分] 单人档案缺少 `**四维得分**` 行")
    if "不肯" not in text:
        errors.append("[缺少不肯] 坐标卡下方缺少原书必备的 `他的“不肯”` 一句话")

    if errors:
        print(f"[FAIL] 质检未通过（共 {len(errors)} 项）：{md_path.name}")
        for e in errors:
            print("  -", e)
        return 1

    print(f"[PASS] 报告通过 V3.0 精简实战版全部质检：{md_path.name}")
    return 0


def main() -> None:
    if len(sys.argv) < 2:
        print("用法: python validate_report.py <报告.md>")
        sys.exit(2)
    sys.exit(validate(Path(sys.argv[1])))


if __name__ == "__main__":
    main()
