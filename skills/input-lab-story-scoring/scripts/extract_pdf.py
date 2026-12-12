#!/usr/bin/env python3
"""Extract reusable PDF text with page anchors for screenplay review."""

import argparse
from pathlib import Path
import sys

try:
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError
except ModuleNotFoundError:
    sys.exit("提取文本需要包含 pypdf 的 Python 运行时。")


def extract_pages(source):
    reader = PdfReader(source)
    if reader.is_encrypted and not reader.decrypt(""):
        raise ValueError("请使用可直接读取的 PDF。")

    sections = []
    review_pages = []
    for number, page in enumerate(reader.pages, 1):
        try:
            text = page.extract_text().strip()
        except (PdfReadError, UnicodeError, ValueError):
            text = ""
        if not text or "\ufffd" in text or "\x00" in text:
            review_pages.append(number)
        sections.append(f"--- PDF 第 {number} 页 ---\n{text}")
    return sections, review_pages


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()

    try:
        if args.output.suffix.lower() != ".txt" or args.input.resolve() == args.output.resolve():
            raise ValueError("请指定独立的 .txt 输出文件。")
        pages, review_pages = extract_pages(args.input)
        if not pages:
            raise ValueError("PDF 中没有页面。")
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text("\n\n".join(pages) + "\n", encoding="utf-8")
    except (OSError, PdfReadError, ValueError) as error:
        parser.exit(2, f"PDF 文本提取失败：{error}\n")

    print(f"已提取 {len(pages)} 页文本。")
    if review_pages:
        print("请核对空白或疑似乱码的 PDF 页：" + "、".join(map(str, review_pages)))


if __name__ == "__main__":
    main()
