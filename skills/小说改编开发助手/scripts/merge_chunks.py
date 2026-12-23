"""Validate and merge mapped extraction files in manifest order, before writing any result."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from split_novel import _resume_status
from validate_final import load_object, require_rows, validate_scenes


def collect_chunks(chunks_dir, results_path):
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
    sources = {name: (chunks_dir / name).read_text(encoding="utf-8") for name in expected}
    valid, reason = _resume_status(str(chunks_dir), "".join(sources.values()), profile)
    if not valid:
        raise ValueError(reason)
    mapping = load_object(results_path)
    if set(mapping) != set(expected):
        raise ValueError(f"提取覆盖不完整：缺失 {sorted(set(expected) - set(mapping))}；多余 {sorted(set(mapping) - set(expected))}")
    if any(not isinstance(path, str) or not Path(path).is_absolute() for path in mapping.values()):
        raise ValueError("extractions.json: 结果路径必须是绝对路径")
    if len({Path(path).resolve() for path in mapping.values()}) != len(expected):
        raise ValueError("不同分块不能复用同一提取文件")

    errors, points, scenes = [], [], []
    for name in expected:
        source = sources[name]
        result = load_object(mapping[name])
        if set(result) != {"points", "scenes"}:
            errors.append(f"{name}: 只接受 points / scenes 两个顶层字段")
        extracted_points = require_rows(result.get("points"), ("chapter", "text"), name + ".points", errors, minimum=0)
        extracted_scenes = validate_scenes(result.get("scenes"), name + ".scenes", errors, web=profile in ("web", "web-recovery"))
        for items, merged, prefix in ((extracted_points, points, "p"), (extracted_scenes, scenes, "s")):
            for index, item in enumerate(items, 1):
                if prefix == "s" and isinstance(item.get("quote"), str) and item["quote"] not in source:
                    errors.append(f"{name}.scenes[{index}]: quote 不在对应原文中")
                merged.append({**item, "source_id": f"{Path(name).stem}:{prefix}{index:04d}"})
    if errors:
        raise ValueError("\n".join(errors))
    return len(expected), points, scenes


def merge(chunks_dir, results_path, output_dir):
    count, points, scenes = collect_chunks(chunks_dir, results_path)
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    for filename, key, items in (("情节点_raw.json", "points", points), ("名场面_raw.json", "scenes", scenes)):
        (output_dir / filename).write_text(json.dumps({key: items, "total": len(items)}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"已核对 {count} 个分块；合并 {len(points)} 个情节点、{len(scenes)} 个名场面")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("chunks_dir", type=Path)
    parser.add_argument("results", type=Path, help="分块名到提取文件绝对路径的 JSON 对象")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        merge(args.chunks_dir, args.results, args.output)
    except (OSError, ValueError) as exc:
        parser.exit(1, f"提取校验失败：{exc}\n")


if __name__ == "__main__":
    main()
