# -*- coding: utf-8 -*-
"""
影谱电视剧项目评估 · 纯机械拆稿与字数/场数统计工具（V2.0）
职责边界：
  - 仅执行可核对的机械操作：文本读取、按集切片、中文字数统计、场次标头识别与索引输出。
  - 严禁预设“场数过少/主角骤降/成本暴涨”等一刀切硬阈值误报（单元剧、群像剧、情景喜剧形态差异极大，节奏好坏由剧作评估结合文本语境判断）。
支持输入：单个 .txt / .md / .docx / .pdf 文件，或已分集的文本目录。
"""
import argparse
import json
import re
import sys
from pathlib import Path

EP_HEADER_RE = re.compile(
    r"(?m)^\s*(?:[#*【\[]*\s*)?(第\s*[0-9一二三四五六七八九十百零两]+\s*[集回话](?:[^\n]{0,30})?|Episode\s*\d+[^\n]{0,30})\s*$"
)
SCENE_HEADER_RE = re.compile(
    r"(?m)^\s*(?:"
    r"第\s*[0-9一二三四五六七八九十百零]+\s*场|"
    r"\d+\s*[-－—–\.]\s*\d+\s*[\.、\s]|"
    r"场景?\s*\d+\s*[:：\.、\s]|"
    r"[^\n]{0,28}(?:日|夜|晨|昏|傍晚|深夜|清晨)\s*[\s/／·\-—]+(?:内|外|内景|外景)"
    r")"
)
CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def read_text_file(path: Path) -> str:
    suf = path.suffix.lower()
    if suf in (".txt", ".md"):
        for enc in ("utf-8", "utf-8-sig", "gb18030", "gbk"):
            try:
                return path.read_text(encoding=enc)
            except UnicodeDecodeError:
                continue
        return path.read_text(encoding="utf-8", errors="ignore")
    if suf == ".docx":
        try:
            import docx  # type: ignore
        except ImportError as exc:
            raise RuntimeError("读取 .docx 需要 python-docx，请先安装或另存为 .txt") from exc
        doc = docx.Document(str(path))
        return "\n".join(p.text for p in doc.paragraphs)
    if suf == ".pdf":
        from pypdf import PdfReader
        pages = [pg.extract_text() or "" for pg in PdfReader(path).pages]
        text = "\n".join(pages)
        if not text.strip():
            raise RuntimeError("检测到该 PDF 几乎无文字层（疑为扫描版图片 PDF），请先 OCR 转为文本后再运行拆稿。")
        return text
    raise RuntimeError(f"不支持的文件格式：{suf}（支持 .txt / .md / .docx / .pdf 或分集目录）")


def split_episodes_from_text(text: str):
    matches = list(EP_HEADER_RE.finditer(text))
    if not matches:
        return [("全稿/单文件", text)]
    episodes = []
    if matches[0].start():
        preamble = text[: matches[0].start()].strip()
        if preamble:
            episodes.append(("前置说明/总大纲", preamble))
    for i, m in enumerate(matches):
        start = m.start()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        title = m.group(1).strip()
        body = text[start:end].strip()
        episodes.append((title, body))
    return episodes


def analyze_unit(label: str, text: str) -> dict:
    cjk_count = len(CJK_RE.findall(text))
    non_ws = len(re.sub(r"\s+", "", text))
    scenes = SCENE_HEADER_RE.findall(text)
    lines = [ln for ln in text.splitlines() if ln.strip()]
    return {
        "label": label,
        "cjk_chars": cjk_count,
        "non_ws_chars": non_ws,
        "line_count": len(lines),
        "detected_scene_headers": len(scenes),
    }


def recommend_dissection_scope(ep_count: int, total_scenes: int) -> dict:
    if total_scenes == 0:
        return {
            "detected_form": "疑似纯大纲/策划案（未检测到分场标头）",
            "recommended_scope": "全剧通读提取《分集主要事件表》，不做逐场剖解；剧作单板块评分封顶 25/30 分。",
        }
    if ep_count <= 10:
        return {
            "detected_form": f"前 {ep_count} 集分场剧本样本",
            "recommended_scope": "已交前 3 集（不足按实交）必做逐场《剧本剖解表》；其余集数输出单集主要事件与节奏摘要（用户指定集数则按指定走）。",
        }
    return {
        "detected_form": f"长体量分场剧本（共 {ep_count} 集）",
        "recommended_scope": "分块并行提取全剧《分集主要事件脉络》，默认逐场精拆前 3 集 ＋ 中段/结局关键转折抽样 1–2 集。",
    }


def main():
    parser = argparse.ArgumentParser(description="影谱电视剧剧本纯机械拆稿与统计工具（V2.0）")
    parser.add_argument("input_path", help="输入剧本文件路径（.txt/.md/.docx/.pdf）或分集文本目录")
    parser.add_argument("--out", help="输出统计 JSON 路径（可选，默认打印到终端）")
    parser.add_argument("--split-dir", help="按集切分输出目录（可选，大剧本强烈建议开启）")
    args = parser.parse_args()

    src = Path(args.input_path)
    if not src.exists():
        print(f"ERROR: 路径不存在 -> {src}", file=sys.stderr)
        sys.exit(1)

    units = []
    if src.is_dir():
        files = sorted(
            [p for p in src.iterdir() if p.is_file() and p.suffix.lower() in (".txt", ".md") and not p.name.startswith("00-")],
            key=lambda p: [int(x) if x.isdigit() else x for x in re.split(r"(\d+)", p.name)],
        )
        if not files:
            print(f"ERROR: 目录内未找到 .txt/.md 分集文件 -> {src}", file=sys.stderr)
            sys.exit(1)
        for f in files:
            txt = read_text_file(f)
            units.append((f.stem, txt))
    else:
        full_text = read_text_file(src)
        units = split_episodes_from_text(full_text)

    split_dir = Path(args.split_dir) if args.split_dir else None
    if split_dir:
        split_dir.mkdir(parents=True, exist_ok=True)

    ep_stats = []
    for idx, (label, body) in enumerate(units, 1):
        st = analyze_unit(label, body)
        st["index"] = idx
        if split_dir:
            safe_name = f"ep{idx:02d}.txt"
            out_file = split_dir / safe_name
            out_file.write_text(body, encoding="utf-8")
            st["slice_file"] = str(out_file)
        ep_stats.append(st)

    total_cjk = sum(x["cjk_chars"] for x in ep_stats)
    total_scenes = sum(x["detected_scene_headers"] for x in ep_stats)
    ep_only = [x for x in ep_stats if "总大纲" not in x["label"]]
    ep_count = len(ep_only) if ep_only else len(ep_stats)
    avg_cjk = round(sum(x["cjk_chars"] for x in ep_only) / ep_count) if ep_count else 0

    result = {
        "source": str(src),
        "unit_count": len(ep_stats),
        "episode_count": ep_count,
        "total_cjk_chars": total_cjk,
        "avg_cjk_per_episode": avg_cjk,
        "min_cjk_episode": min((x["cjk_chars"] for x in ep_only), default=0),
        "max_cjk_episode": max((x["cjk_chars"] for x in ep_only), default=0),
        "total_detected_scenes": total_scenes,
        "dissection_guidance": recommend_dissection_scope(ep_count, total_scenes),
        "episodes": ep_stats,
    }

    payload = json.dumps(result, ensure_ascii=False, indent=2)
    if args.out:
        out_p = Path(args.out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(payload, encoding="utf-8")
        print(f"OK stats written: {out_p} (episodes={ep_count}, total_cjk={total_cjk:,}, avg={avg_cjk:,})")
    else:
        print(payload)


if __name__ == "__main__":
    main()
