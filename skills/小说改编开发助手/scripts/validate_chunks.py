"""Check plot points and key scenes using the same rules as the merger."""

import argparse
from pathlib import Path

from merge_chunks import collect_chunks


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("chunks_dir", type=Path)
    parser.add_argument("results", type=Path, nargs="?", help="可传提取目录或映射文件，默认读取分块目录上一级的 extractions.json")
    args = parser.parse_args()
    try:
        count, points, scenes = collect_chunks(args.chunks_dir, args.results or args.chunks_dir.parent / "extractions.json")
    except (OSError, ValueError) as exc:
        parser.exit(1, f"[FAIL] {exc}\n")
    print(f"[PASS] {count} 个分块；情节点 {len(points)} 条，名场面 {len(scenes)} 条")


if __name__ == "__main__":
    main()
