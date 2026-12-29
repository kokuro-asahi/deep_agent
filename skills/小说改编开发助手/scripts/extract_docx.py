"""Fallback for unparsed Word documents, preserving body paragraph and table order."""
import argparse
from pathlib import Path

from docx import Document
from docx.text.paragraph import Paragraph


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    if args.output.suffix.lower() != ".txt" or args.source.resolve() == args.output.resolve():
        parser.error("请指定独立的 TXT 输出文件")
    try:
        blocks = []
        for item in Document(args.source).iter_inner_content():
            if isinstance(item, Paragraph):
                blocks.append(item.text)
            else:
                for row in item.rows:
                    blocks.append("\t".join(cell.text for cell in row.cells))
        text = "\n".join(blocks)
        if not text.strip():
            parser.error("未提取到正文，请检查是否为扫描件")
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("x", encoding="utf-8") as stream:
            stream.write(text)
    except Exception as error:
        parser.exit(1, f"DOCX 提取失败：{error}\n")
    print(f"已提取 {len(text)} 字符至 {args.output}")


if __name__ == "__main__":
    main()
