#!/usr/bin/env python3
"""Apply the novel adaptation report's Word typography without changing text."""

import argparse
from pathlib import Path

from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Pt


def style_paragraph(paragraph, *, in_table=False):
    heading = paragraph.style.name.startswith(("Heading", "Title"))
    paragraph.paragraph_format.left_indent = Pt(0)
    paragraph.paragraph_format.right_indent = Pt(0)
    paragraph.paragraph_format.first_line_indent = Pt(0 if in_table else 21)
    properties = paragraph._p.get_or_add_pPr()
    for numbering in list(properties.findall(qn("w:numPr"))):
        properties.remove(numbering)
    indent = properties.find(qn("w:ind"))
    if indent is not None:
        # Clear Word's character-based indents as well as point-based ones.
        for key in ("leftChars", "rightChars", "hanging", "hangingChars", "firstLineChars"):
            indent.attrib.pop(qn("w:" + key), None)
        if not in_table:
            indent.set(qn("w:firstLineChars"), "200")
    for run in paragraph.runs:
        run.font.name = "宋体"
        run.font.size = Pt(10.5)
        run._element.get_or_add_rPr().rFonts.set(qn("w:eastAsia"), "宋体")
        if heading:
            run.bold = True


def format_table(table):
    properties = table._tbl.tblPr
    borders = properties.find(qn("w:tblBorders"))
    if borders is None:
        borders = OxmlElement("w:tblBorders")
        properties.append(borders)
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        element = borders.find(qn("w:" + edge))
        if element is None:
            element = OxmlElement("w:" + edge)
            borders.append(element)
        for key, value in (("val", "single"), ("sz", "4"), ("color", "auto")):
            element.set(qn("w:" + key), value)
    for row in table.rows:
        for cell in row.cells:
            for paragraph in cell.paragraphs:
                style_paragraph(paragraph, in_table=True)
            for nested in cell.tables:
                format_table(nested)


def format_document(document):
    for name in ("Normal", "Title", *(f"Heading {index}" for index in range(1, 10))):
        style = document.styles[name]
        style.font.name = "宋体"
        style.font.size = Pt(10.5)
        style.element.get_or_add_rPr().rFonts.set(qn("w:eastAsia"), "宋体")
    for paragraph in document.paragraphs:
        style_paragraph(paragraph)
    for table in document.tables:
        format_table(table)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    args = parser.parse_args()
    try:
        document = Document(args.input)
        format_document(document)
        document.save(args.input)
    except (OSError, ValueError) as error:
        parser.exit(2, f"Word 格式处理失败：{error}\n")


if __name__ == "__main__":
    main()
