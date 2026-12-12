#!/usr/bin/env python3
"""Convert the ten-section Markdown report to styled Word and a delivery manifest."""

import argparse
from io import BytesIO
import json
from pathlib import Path
import re

from docx import Document
from markdown_it import MarkdownIt

from format_docx import format_document


SECTIONS = (
    "作品数据信息", "一句话介绍", "三百字简介", "故事大纲", "人物设定分析",
    "世界观与背景设定", "同类型作品优缺点对比", "影视改编多维度分析",
    "赛道分型对标与打分分析", "作者影视化信息汇总",
)


def inline(paragraph, children):
    bold = italic = False
    links = []
    for token in children or []:
        if token.type in ("strong_open", "strong_close"):
            bold = token.type == "strong_open"
        elif token.type in ("em_open", "em_close"):
            italic = token.type == "em_open"
        elif token.type == "link_open":
            links.append(token.attrGet("href"))
        elif token.type == "link_close":
            paragraph.add_run(f" ({links.pop()})")
        else:
            value = "\n" if token.type in ("softbreak", "hardbreak") else token.content
            run = paragraph.add_run(value)
            run.bold, run.italic = bold, italic


def convert(markdown):
    tokens = MarkdownIt("commonmark").enable("table").parse(markdown)
    titles = [tokens[index + 1].content for index, token in enumerate(tokens)
              if token.type == "heading_open" and token.tag == "h2"]
    expected = [f"{number}、{title}" for number, title in zip(
        ("一", "二", "三", "四", "五", "六", "七", "八", "九", "十"), SECTIONS)]
    if [re.sub(r"\s+", "", title) for title in titles] != expected:
        raise ValueError("报告须按模板顺序包含一至十的全部二级标题")
    document = Document()
    paragraph = table = cells = None
    cell_index = 0
    lists = []
    pending_prefix = ""
    for index, token in enumerate(tokens):
        kind = token.type
        if kind in ("ordered_list_open", "bullet_list_open"):
            lists.append({"ordered": kind == "ordered_list_open", "next": int(token.attrGet("start") or 1)})
        elif kind in ("ordered_list_close", "bullet_list_close"):
            lists.pop()
        elif kind == "list_item_open":
            listing = lists[-1]
            pending_prefix = f"{listing['next']}. " if listing["ordered"] else "• "
            listing["next"] += 1
        elif kind == "list_item_close":
            pending_prefix = ""
        elif kind == "heading_open":
            paragraph = document.add_heading(level=int(token.tag[1:]))
        elif kind == "paragraph_open":
            paragraph = document.add_paragraph(pending_prefix)
            pending_prefix = ""
        elif kind == "table_open":
            first_row = tokens[index + 1:]
            columns = 0
            for item in first_row:
                if item.type == "tr_close":
                    break
                columns += item.type in ("th_open", "td_open")
            table = document.add_table(rows=0, cols=columns)
        elif kind == "tr_open":
            cells = table.add_row().cells
            cell_index = 0
        elif kind in ("th_open", "td_open"):
            paragraph = cells[cell_index].paragraphs[0]
            cell_index += 1
        elif kind == "inline":
            inline(paragraph, token.children)
        elif kind == "table_close":
            table = None
        elif kind in ("fence", "code_block"):
            document.add_paragraph(token.content)
    format_document(document)
    return document


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--manifest", type=Path)
    args = parser.parse_args()
    source, output = args.source.resolve(), args.output.resolve()
    manifest = (args.manifest or output.with_suffix(".manifest.json")).resolve()
    try:
        if source.suffix.lower() != ".md" or output.suffix.lower() != ".docx":
            raise ValueError("输入须为 .md，输出须为 .docx")
        if manifest.suffix.lower() != ".json" or manifest in (source, output):
            raise ValueError("交付清单须为独立的 .json 文件")
        if output.exists() or manifest.exists():
            raise ValueError("输出或交付清单已有文件，请选择新路径")
        document = convert(source.read_text(encoding="utf-8-sig"))
        buffer = BytesIO()
        document.save(buffer)
        output.parent.mkdir(parents=True, exist_ok=True)
        with output.open("xb") as stream:
            stream.write(buffer.getbuffer())
        files = [{"path": str(source)}, {"path": str(output)}]
        manifest.parent.mkdir(parents=True, exist_ok=True)
        with manifest.open("x", encoding="utf-8") as stream:
            json.dump({"version": 1, "files": files}, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
    except (OSError, ValueError) as error:
        parser.exit(2, f"报告生成失败：{error}\n")
    print(json.dumps({"status": "succeeded", "path": str(output), "manifest_path": str(manifest),
                      "files": files}, ensure_ascii=False))


if __name__ == "__main__":
    main()
