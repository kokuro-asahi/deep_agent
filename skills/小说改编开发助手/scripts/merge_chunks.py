"""Validate and merge mapped extraction files in manifest order, before writing any result."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from split_novel import _resume_status
from validate_final import load_object, require_rows, validate_scenes


# Every mapping must remain one character so we can restore the original excerpt.
PUNCTUATION = str.maketrans({
    **{chr(code): chr(code - 0xFEE0) for code in range(0xFF01, 0xFF5F)
       if not chr(code - 0xFEE0).isalnum()},
    **{c: '"' for c in "“”「」『』"}, "‘": "'", "’": "'", "。": ".", "【": "[", "】": "]",
})


def compact(text):
    return "".join(text.translate(PUNCTUATION).split())


def load_extraction(path):
    # Accept a single fenced JSON document, never guess missing or broken content.
    text = Path(path).read_text(encoding="utf-8-sig").strip()
    lines = text.splitlines()
    if len(lines) >= 3 and lines[0].lower() in ("```json", "```") and lines[-1] == "```":
        text = "\n".join(lines[1:-1])
    result = json.loads(text)
    if not isinstance(result, dict):
        raise ValueError(f"{Path(path).name}: 顶层必须是对象")
    return result


def resolve_quotes(scenes, source, name, errors, *, skip_unmatched=False):
    """Expand unique, ordered anchors using only the verified chunk text."""
    if not isinstance(scenes, list):
        return
    normalized = offsets = None
    skipped = set()
    for index, scene in enumerate(scenes):
        if not isinstance(scene, dict):
            continue
        label = f"{name}.scenes[{index}]"
        single = "quote_span" not in scene
        if single:
            quote = scene.get("quote")
            if not isinstance(quote, str) or not quote.strip() or quote in source:
                continue
            start = end = quote
        else:
            label += ".quote_span"
            span = scene.pop("quote_span")
            if "quote" in scene or "quote_omitted_reason" in scene:
                errors.append(f"{label}: 不可同时提交 quote 或省略标记")
                continue
            if not (isinstance(span, list) and len(span) == 2
                    and all(isinstance(x, str) and x.strip() for x in span)):
                errors.append(f"{label}: 需要非空的首尾两段原文")
                continue
            start, end = span
        search = source
        use_offsets = single or start not in source or end not in source
        if use_offsets:
            if normalized is None:
                normalized = compact(source)
                offsets = [i for i, char in enumerate(source) if not char.isspace()]
            search = normalized
            start, end = compact(start), compact(end)
        left = search.find(start)
        right = search.find(end)
        if left < 0 or right < 0:
            if single:
                mismatch = f"{label}.quote 不在对应原文中，请按从 0 开始的下标核对"
            else:
                mismatch = f"{label}: {'开头' if left < 0 else '结尾'}未找到，请核对原文"
        elif search.find(start, left + 1) >= 0 or search.find(end, right + 1) >= 0:
            mismatch = f"{label}: 定位不唯一，请延长首尾片段"
        elif not single and right < left + len(start):
            mismatch = f"{label}: 首尾顺序错误或重叠"
        else:
            stop = right + len(end)
            if use_offsets:
                left, stop = offsets[left], offsets[stop - 1] + 1
            scene["quote"] = source[left:stop]
            continue
        if skip_unmatched:
            print(f"[WARN] {mismatch}，已跳过该场面，保留本块其他内容", file=sys.stderr)
            skipped.add(index)
        else:
            errors.append(mismatch)
    if skipped:
        scenes[:] = [scene for i, scene in enumerate(scenes) if i not in skipped]


def validate_chunk(result, source, name, profile):
    errors = []
    if set(result) != {"points", "scenes"}:
        errors.append(f"{name}: 只接受 points / scenes 两个顶层字段")
    points = require_rows(result.get("points"), ("chapter", "text"), name + ".points", errors, minimum=0)
    resolve_quotes(result.get("scenes"), source, name, errors, skip_unmatched=profile == "default")
    scenes = validate_scenes(result.get("scenes"), name + ".scenes", errors, web=profile in ("web", "web-recovery"))
    if errors:
        raise ValueError("\n".join(errors))
    return points, scenes


def collect_chunks(chunks_dir, results_path, *, pending=None, issues=None):
    """Shared, read-only check for the two extraction modules."""
    chunks_dir, results_path = map(Path, (chunks_dir, results_path))
    manifest = load_object(chunks_dir / "split_manifest.json")
    profile = manifest.get("execution_profile", "default")
    if profile not in ("default", "web", "web-recovery"):
        raise ValueError("split_manifest.execution_profile: 不支持的执行模式")
    entries = manifest.get("chunks")
    if not isinstance(entries, list) or not entries:
        raise ValueError("split_manifest.chunks: 必须包含全书分块")
    expected = [f"chunk_{index:03d}.txt" for index in range(1, len(entries) + 1)]
    if any(not isinstance(item, dict) or item.get("file") != name for item, name in zip(entries, expected)):
        raise ValueError("split_manifest: 分块名称或顺序错误")
    sources = {}
    valid, reason = _resume_status(str(chunks_dir), None, profile, sources=sources)
    if not valid:
        raise ValueError(reason)
    if results_path.is_dir():
        # Only inspect the explicitly selected book's extraction directory.
        mapping = {path.stem + ".txt": str(path.absolute())
                   for path in results_path.glob("chunk_*.json") if path.is_file()}
    else:
        mapping = load_object(results_path)
    # Resume uses the same quote and schema checks as a full merge.
    if pending is not None:
        pending.extend(name for name in expected if name not in mapping)
        expected = [name for name in expected if name in mapping]
    if set(mapping) != set(expected):
        raise ValueError(f"提取覆盖不完整：缺失 {sorted(set(expected) - set(mapping))}；多余 {sorted(set(mapping) - set(expected))}")
    if any(not isinstance(path, str) or not Path(path).is_absolute() for path in mapping.values()):
        raise ValueError("extractions.json: 结果路径必须是绝对路径")
    if len({Path(path).resolve() for path in mapping.values()}) != len(expected):
        raise ValueError("不同分块不能复用同一提取文件")

    errors, points, scenes = [], [], []
    for name in expected:
        try:
            result = load_extraction(mapping[name])
            rows = validate_chunk(result, sources[name], name, profile)
        except (OSError, ValueError) as exc:
            if pending is not None:
                pending.append(name)
                if issues is not None:
                    issues[Path(name).stem] = str(exc)
            else:
                errors.append(f"{name} → {mapping[name]}: {exc}")
            continue
        if pending is None:
            for items, merged, prefix in ((rows[0], points, "p"), (rows[1], scenes, "s")):
                for index, item in enumerate(items, 1):
                    merged.append({**item, "source_id": f"{Path(name).stem}:{prefix}{index:04d}"})
    if errors:
        raise ValueError("\n".join(errors))
    return len(expected), points, scenes


def review_index(points, scenes):
    """Flag possible overlaps without changing source IDs or segment boundaries."""
    chapters, repeats = {}, {}
    for rows, field in ((points, "text"), (scenes, "description")):
        for row in rows:
            sid = row["source_id"]
            chunk = sid.split(":")[0]
            chapter = chapters.setdefault(row["chapter"].strip(), {})
            chapter.setdefault(chunk, sid)
            key = (field, "".join(row[field].split()))
            repeats.setdefault(key, []).append(sid)
    lines = [f"跨块章节 {title} " + " ".join(ids.values())
             for title, ids in chapters.items() if len(ids) > 1]
    for ids in repeats.values():
        if len({sid.split(":")[0] for sid in ids}) > 1:
            lines.append("跨块同文 " + " ".join(ids))
    return lines


def merge(chunks_dir, results_path, output_dir):
    count, points, scenes = collect_chunks(chunks_dir, results_path)
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    for filename, key, items in (("情节点_raw.json", "points", points), ("名场面_raw.json", "scenes", scenes)):
        (output_dir / filename).write_text(json.dumps({key: items, "total": len(items)}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    # Keep every event and scene ID in order, omit long verbatim excerpts.
    lines = ["# 全书分析索引（情节点序号对应 segments.end）"]
    for i, item in enumerate(points, 1):
        lines.append(f"{i} {item['source_id']} {item['chapter']} {item['text']}")
    lines.append("## 名场面")
    for item in scenes:
        lines.append(f"{item['source_id']} {item['chapter']} {item['name']} {item['description']}")
    flags = review_index(points, scenes)
    if flags:
        lines.extend(["## 跨块复核（章节列出各块首条记录，同文仅为候选）", *flags])
    (output_dir / "analysis_digest.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"已核对 {count} 个分块；合并 {len(points)} 个情节点、{len(scenes)} 个名场面")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("chunks_dir", type=Path)
    parser.add_argument("results", type=Path, help="本书提取目录或分块路径映射 JSON")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        merge(args.chunks_dir, args.results, args.output)
    except (OSError, ValueError) as exc:
        parser.exit(1, f"提取校验失败：{exc}\n")


if __name__ == "__main__":
    main()
