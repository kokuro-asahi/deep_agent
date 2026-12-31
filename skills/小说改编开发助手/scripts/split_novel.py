#!/usr/bin/env python3
"""Split a long novel text into ~15k-character chunks at chapter boundaries.

Usage: python split_novel.py <input.txt> <output_dir>

Split strategy:
1. Detect chapter boundaries via common heading patterns
2. Greedily pack chapters into chunks of ~15k characters (range: 10k-20k)
3. Output chunk_001.txt, chunk_002.txt, etc. + split_manifest.json
"""

import argparse
import sys
import os
import re
import json
import hashlib
from dataclasses import dataclass, field


# ---------------------------------------------------------------------------
# Chapter heading patterns (Chinese + English)
# ---------------------------------------------------------------------------
# Each pattern must match an entire line that looks like a chapter title.
# We intentionally omit bare "1、xxx" patterns because they false-positive on
# numbered lists in body text.  A number-dot heading is only accepted when the
# text after the number is short (≤20 chars) — a reasonable chapter-title length.
CHAPTER_PATTERNS: list[str] = [
    # 第一章 xxx / 第3节 / 第五回 / 第十二卷 / 第一百二十三篇
    r"^第[一二三四五六七八九十百千零\d]+[章节回卷集篇幕][ \t]*[^\n]*$",
    # Chapter 1 / Chapter 12: The Beginning
    r"^[Cc][Hh][Aa][Pp][Tt][Ee][Rr][ \t]+\d+[ \t]*[^\n]*$",
    # 【标题】 — full-width bracket headings (content ≤ 20 chars)
    r"^【[^】]{1,20}】[ \t]*$",
    # "序章" / "尾声" / "楔子" / "番外" standalone, optionally followed by
    # a space and a short title (≤20 chars).  Bare "序" omitted (too ambiguous).
    r"^(?:序章|楔子|引子|尾声|番外|后记|前言|终章)(?:[ \t]+[^\n]{1,20})?$",
]

CHAPTER_RE = re.compile("|".join(f"(?:{p})" for p in CHAPTER_PATTERNS), re.MULTILINE)

# Chunk size parameters (in characters)
TARGET_CHUNK_SIZE: int = 15_000   # ideal size
MIN_CHUNK_SIZE: int = 10_000       # won't flush a chunk smaller than this
MAX_CHUNK_SIZE: int = 20_000       # will flush before exceeding this
MANIFEST_VERSION: int = 2
SPLIT_PROFILES = {
    "default": {"target": 15_000, "min": 10_000, "max": 20_000},
    "web": {"target": 22_000, "min": 15_000, "max": 25_000},
    "web-recovery": {"target": 4_000, "min": 3_000, "max": 5_000},
}


# ---------------------------------------------------------------------------
# Data structures
# ---------------------------------------------------------------------------
@dataclass
class Chapter:
    """A single chapter extracted from the novel."""
    title: str              # the matched heading line (stripped)
    start_char: int         # position in original text (inclusive)
    end_char: int           # position in original text (exclusive)
    text: str               # full text including the heading line


@dataclass
class Chunk:
    """A chunk composed of one or more consecutive chapters."""
    text: str
    start_char: int
    end_char: int
    chapter_titles: list[str] = field(default_factory=list)


def _merge_tiny_tail(chunks: list[Chunk]) -> list[Chunk]:
    """Merge only a final tiny chunk when the documented max stays intact."""
    if len(chunks) < 2 or len(chunks[-1].text) >= MIN_CHUNK_SIZE:
        return chunks
    previous, tail = chunks[-2], chunks[-1]
    if len(previous.text) + len(tail.text) > MAX_CHUNK_SIZE:
        return chunks
    chunks[-2] = Chunk(
        text=previous.text + tail.text,
        start_char=previous.start_char,
        end_char=tail.end_char,
        chapter_titles=previous.chapter_titles + tail.chapter_titles,
    )
    chunks.pop()
    return chunks


# ---------------------------------------------------------------------------
# Step 1: Find chapter heading positions
# ---------------------------------------------------------------------------
def find_chapter_boundaries(text: str) -> list[tuple[int, str]]:
    """Return a sorted list of (char_position, heading_text) for every
    chapter heading found in *text*.  Only matches at the very start of a
    line are accepted.
    """
    boundaries: list[tuple[int, str]] = []
    for m in CHAPTER_RE.finditer(text):
        start = m.start()
        # Ensure the match really is at the beginning of a line
        if start == 0 or text[start - 1] == "\n":
            heading = m.group().strip()
            boundaries.append((start, heading))
    return boundaries


# ---------------------------------------------------------------------------
# Step 2: Cut text into chapters
# ---------------------------------------------------------------------------
def split_into_chapters(text: str, boundaries: list[tuple[int, str]]) -> list[Chapter]:
    """Given sorted boundary positions, slice *text* into Chapter objects.

    If there is text before the first heading, it becomes a chapter with
    title "(前言/序文)".
    """
    if not boundaries:
        return []

    chapters: list[Chapter] = []

    # Text before the first chapter heading (if any)
    first_pos = boundaries[0][0]
    if first_pos > 0:
        preamble = text[:first_pos]
        if preamble.strip():  # skip if it's only whitespace
            chapters.append(Chapter(
                title="(前言/序文)",
                start_char=0,
                end_char=first_pos,
                text=preamble,
            ))

    # Each chapter runs from its heading to the next heading (or EOF)
    for i, (pos, heading) in enumerate(boundaries):
        next_pos = boundaries[i + 1][0] if i + 1 < len(boundaries) else len(text)
        chapters.append(Chapter(
            title=heading,
            start_char=pos,
            end_char=next_pos,
            text=text[pos:next_pos],
        ))

    return chapters


# ---------------------------------------------------------------------------
# Step 3: Pack chapters into chunks
# ---------------------------------------------------------------------------
def pack_chapters_into_chunks(chapters: list[Chapter]) -> list[Chunk]:
    """Greedily pack consecutive chapters into chunks.

    Algorithm:
      - Accumulate chapters into the current chunk.
      - When adding the next chapter would exceed MAX_CHUNK_SIZE **and** the
        current chunk already meets MIN_CHUNK_SIZE, flush the current chunk
        and start a new one.
      - At the end, if the last chunk is too small (< MIN_CHUNK_SIZE) and
        there is a previous chunk, merge it into the previous chunk — unless
        merging would make the previous chunk absurdly large (> 2×MAX).
    """
    if not chapters:
        return []

    chunks: list[Chunk] = []
    buf_chapters: list[Chapter] = []
    buf_size: int = 0

    def flush() -> None:
        nonlocal buf_chapters, buf_size
        if not buf_chapters:
            return
        combined_text = "".join(ch.text for ch in buf_chapters)
        chunks.append(Chunk(
            text=combined_text,
            start_char=buf_chapters[0].start_char,
            end_char=buf_chapters[-1].end_char,
            chapter_titles=[ch.title for ch in buf_chapters],
        ))
        buf_chapters = []
        buf_size = 0

    for ch in chapters:
        ch_len = len(ch.text)
        # Would adding this chapter exceed the max?
        if buf_size + ch_len > MAX_CHUNK_SIZE and buf_size >= MIN_CHUNK_SIZE:
            flush()
        buf_chapters.append(ch)
        buf_size += ch_len

    # Flush whatever remains
    flush()

    return _merge_tiny_tail(chunks)


# ---------------------------------------------------------------------------
# Fallback: hard split by character count (no chapter boundaries)
# ---------------------------------------------------------------------------
def hard_split(text: str) -> list[Chunk]:
    """Split text into fixed-size chunks when no chapter boundaries exist."""
    chunks: list[Chunk] = []
    start = 0
    while start < len(text):
        end = min(start + TARGET_CHUNK_SIZE, len(text))
        # Try to avoid cutting in the middle of a line:
        # look for the last newline within the last 1000 chars of the slice
        if end < len(text):
            search_start = max(start, end - 1000)
            last_nl = text.rfind("\n", search_start, end)
            if last_nl > start:
                end = last_nl + 1  # include the newline in this chunk
        chunks.append(Chunk(
            text=text[start:end],
            start_char=start,
            end_char=end,
            chapter_titles=[],
        ))
        start = end
    return _merge_tiny_tail(chunks)


def enforce_max_size(chunks: list[Chunk]) -> list[Chunk]:
    """Hard-split any oversized packed chunk while preserving global offsets."""
    result: list[Chunk] = []
    for chunk in chunks:
        if len(chunk.text) <= MAX_CHUNK_SIZE:
            result.append(chunk)
            continue
        print(
            f"  Oversized chapter group ({len(chunk.text):,} chars); splitting inside chapter text."
        )
        for part in hard_split(chunk.text):
            result.append(
                Chunk(
                    text=part.text,
                    start_char=chunk.start_char + part.start_char,
                    end_char=chunk.start_char + part.end_char,
                    chapter_titles=list(chunk.chapter_titles),
                )
            )
    return _merge_tiny_tail(result)


# ---------------------------------------------------------------------------
# Orchestrator
# ---------------------------------------------------------------------------
def split_text(text: str) -> list[Chunk]:
    """Main entry point: split novel text into chunks."""
    # Step 1: find chapter boundaries
    boundaries = find_chapter_boundaries(text)

    if not boundaries:
        # No chapters detected — fall back to hard split
        print("  No chapter headings detected; splitting by character count.")
        return hard_split(text)

    print(f"  Found {len(boundaries)} chapter headings.")

    # Step 2: cut into chapters
    chapters = split_into_chapters(text, boundaries)

    # Step 3: pack into chunks
    chunks = pack_chapters_into_chunks(chapters)

    return enforce_max_size(chunks)


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _sha256_file(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def split_web_recovery(text: str, start: int = 0) -> list[Chunk]:
    """Bisect a failed web reading unit; keep every character and source offset."""
    if len(text) <= SPLIT_PROFILES["web-recovery"]["max"]:
        return [Chunk(text, start, start + len(text), [title for _, title in find_chapter_boundaries(text)])]
    middle = len(text) // 2
    boundary = text.rfind("\n", max(1, middle - 250), middle + 250)
    if boundary > 0:
        middle = boundary + 1
    return split_web_recovery(text[:middle], start) + split_web_recovery(text[middle:], start + middle)


def _resume_status(output_dir: str, text: str | None, profile: str = "default", *, sources=None) -> tuple[bool, str]:
    """Verify the split and optionally retain the exact text used for validation."""
    manifest_path = os.path.join(output_dir, "split_manifest.json")
    if not os.path.isfile(manifest_path):
        return False, "目录非空但缺少 split_manifest.json"
    try:
        with open(manifest_path, "r", encoding="utf-8") as handle:
            manifest = json.load(handle)
    except (OSError, json.JSONDecodeError) as exc:
        return False, f"split_manifest.json 无法解析：{exc}"
    if not isinstance(manifest, dict):
        return False, "split_manifest.json 顶层不是对象"
    if manifest.get("manifest_version") != MANIFEST_VERSION:
        return False, "旧 manifest 没有可靠输入指纹；请改用新的空输出目录"
    if text is not None:
        expected_hash = _sha256_text(text)
        if manifest.get("source_sha256") != expected_hash:
            return False, "现有 manifest 属于另一份输入（SHA-256 不一致）"
        if manifest.get("total_chars") != len(text):
            return False, "现有 manifest 的 total_chars 与输入不一致"
    combined = hashlib.sha256()
    params = manifest.get("split_params")
    expected_params = SPLIT_PROFILES.get(profile)
    if expected_params is None or manifest.get("execution_profile", "default") != profile:
        return False, "现有 manifest 的执行模式与当前请求不一致"
    # Resume verified existing chunks without changing their numbering or boundaries.
    legacy_default = profile == "default" and params == {"target": 30_000, "min": 18_000, "max": 39_000}
    if params != expected_params and not legacy_default:
        return False, "现有 manifest 的切分参数与当前脚本不一致"
    chunks = manifest.get("chunks")
    if not isinstance(chunks, list) or manifest.get("chunk_count") != len(chunks):
        return False, "现有 manifest 的 chunk_count/chunks 不一致"
    cursor = 0
    for i, item in enumerate(chunks, 1):
        if not isinstance(item, dict):
            return False, f"manifest.chunks[{i}] 不是对象"
        expected_name = f"chunk_{i:03d}.txt"
        if item.get("file") != expected_name:
            return False, f"manifest.chunks[{i}].file 编号不连续"
        path = os.path.join(output_dir, expected_name)
        if not os.path.isfile(path):
            return False, f"缺少现有分块 {expected_name}"
        if item.get("start_char") != cursor:
            return False, f"{expected_name} 的 start_char 与前一块不连续"
        try:
            with open(path, "rb") as handle:
                raw = handle.read()
            chunk = raw.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
            char_count = len(chunk)
        except (OSError, UnicodeDecodeError) as exc:
            return False, f"{expected_name} 无法读取：{exc}"
        if item.get("char_count") != char_count:
            return False, f"{expected_name} 的 char_count 与文件不一致"
        if char_count > params["max"]:
            return False, f"{expected_name} 超过当前模式的单块上限"
        if item.get("end_char") != cursor + char_count:
            return False, f"{expected_name} 的 end_char 与文件不一致"
        if item.get("sha256") != hashlib.sha256(raw).hexdigest():
            return False, f"{expected_name} 的 SHA-256 与 manifest 不一致"
        combined.update(chunk.encode("utf-8"))
        if sources is not None:
            sources[expected_name] = chunk
        cursor += char_count
    if combined.hexdigest() != manifest.get("source_sha256"):
        return False, "分块拼接后的全文 SHA-256 与 manifest 不一致"
    if cursor != manifest.get("total_chars"):
        return False, "现有分块没有连续覆盖全文"
    return True, f"已验证 {len(chunks)} 个分块与当前输入完全一致"


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def main() -> None:
    global TARGET_CHUNK_SIZE, MIN_CHUNK_SIZE, MAX_CHUNK_SIZE
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input")
    parser.add_argument("output_dir")
    parser.add_argument("--profile", choices=SPLIT_PROFILES, default="default")
    args = parser.parse_args()
    input_path, output_dir = args.input, args.output_dir
    params = SPLIT_PROFILES[args.profile]
    TARGET_CHUNK_SIZE, MIN_CHUNK_SIZE, MAX_CHUNK_SIZE = (params[key] for key in ("target", "min", "max"))

    if not os.path.exists(input_path):
        print(f"Error: File not found: {input_path}")
        sys.exit(1)

    raw_bytes = open(input_path, "rb").read()
    text = None
    for enc in ("utf-8-sig", "gb18030"):
        try:
            text = raw_bytes.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        text = raw_bytes.decode("utf-8", errors="replace")
    text = text.replace("\r\n", "\n").replace("\r", "\n")

    if os.path.isdir(output_dir) and os.listdir(output_dir):
        resumable, message = _resume_status(output_dir, text, args.profile)
        if resumable:
            print(f"Resume: {message}；保留现有分块，不重复覆盖。")
            return
        print(f"Error: 输出目录非空且不可安全续跑：{message}", file=sys.stderr)
        print("请改用新的空目录，或在确认无用后由人工清理该目录。", file=sys.stderr)
        sys.exit(1)
    os.makedirs(output_dir, exist_ok=True)

    print(f"Total characters: {len(text):,}")

    chunks = split_web_recovery(text) if args.profile == "web-recovery" else split_text(text)
    print(f"Split into {len(chunks)} chunk(s)")

    manifest: dict = {
        "manifest_version": MANIFEST_VERSION,
        "execution_profile": args.profile,
        "source_file": os.path.basename(input_path),
        "source_sha256": _sha256_text(text),
        "total_chars": len(text),
        "chunk_count": len(chunks),
        "split_params": {
            "target": TARGET_CHUNK_SIZE,
            "min": MIN_CHUNK_SIZE,
            "max": MAX_CHUNK_SIZE,
        },
        "chunks": [],
    }

    for i, chunk in enumerate(chunks, 1):
        chunk_name = f"chunk_{i:03d}.txt"
        chunk_path = os.path.join(output_dir, chunk_name)

        with open(chunk_path, "w", encoding="utf-8") as f:
            f.write(chunk.text)

        manifest["chunks"].append({
            "file": chunk_name,
            "start_char": chunk.start_char,
            "end_char": chunk.end_char,
            "char_count": len(chunk.text),
            "sha256": _sha256_file(chunk_path),
            "chapter_range": chunk.chapter_titles,
        })

        # Pretty-print summary
        ch_summary = ""
        if chunk.chapter_titles:
            first = chunk.chapter_titles[0]
            last = chunk.chapter_titles[-1]
            if first == last:
                ch_summary = f"  [{first}]"
            else:
                ch_summary = f"  [{first} ~ {last}]"
        print(f"  {chunk_name}: {len(chunk.text):,} chars (pos {chunk.start_char}-{chunk.end_char}){ch_summary}")

    manifest_path = os.path.join(output_dir, "split_manifest.json")
    with open(manifest_path, "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)

    print(f"Manifest written to {manifest_path}")


if __name__ == "__main__":
    main()
