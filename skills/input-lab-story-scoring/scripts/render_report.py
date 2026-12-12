#!/usr/bin/env python3
"""Validate story review data and render a Chinese PDF from it."""

import argparse
from decimal import Decimal
from html import escape
from io import BytesIO
import json
from math import cos, pi, sin
import os
from pathlib import Path

from reportlab.lib.colors import HexColor
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib import textsplit
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont, TTFError
from reportlab.platypus import (
    BaseDocTemplate, CondPageBreak, Flowable, Frame, KeepTogether, NextPageTemplate, PageBreak,
    PageTemplate, Paragraph, Spacer, Table, TableStyle,
)
from reportlab.platypus.doctemplate import LayoutError

DIMENSIONS = (
    ("D01", "故事前提与类型体验", "前提与类型", 10),
    ("D02", "人物与核心关系", "人物与关系", 15),
    ("D03", "结构与因果", "结构与因果", 15),
    ("D04", "冲突升级与代价", "冲突与代价", 10),
    ("D05", "节奏、场景与对白", "节奏与对白", 10),
    ("D06", "信息设计与叙事视角", "信息与视角", 10),
    ("D07", "人物弧与情感进展", "人物弧与情感", 10),
    ("D08", "高潮与结局", "高潮与结局", 10),
    ("D09", "主题与作者视角", "主题与视角", 5),
    ("D10", "电影化叙事", "电影化叙事", 5),
)
DIMENSION_TITLES = {key: title for key, title, _, _ in DIMENSIONS}
BANDS = (
    (90, "极为突出"), (80, "非常优秀"), (75, "故事扎实"), (60, "基本成立"),
    (40, "关键环节薄弱"), (20, "故事机制尚未立稳"),
)
TENTH = Decimal("0.1")

PAGE_W, PAGE_H = A4
MARGIN = 54
CONTENT = PAGE_W - 2 * MARGIN
INK = HexColor("#132A30")
MUTED = HexColor("#496167")
ACCENT = HexColor("#0C665A")
MINT = HexColor("#B8E4D7")
PALE = HexColor("#EAF5F1")
PAPER = HexColor("#F6F8F7")
RULE = HexColor("#D7E3E0")
WHITE = HexColor("#FFFFFF")
DARK = HexColor("#102C31")
LIGHT_RULE = HexColor("#396166")


def require_text(record, keys, where):
    if not isinstance(record, dict):
        raise ValueError(f"{where} 必须是对象")
    for key in keys:
        if not isinstance(record.get(key), str) or not record[key].strip():
            raise ValueError(f"{where}.{key} 必须填写文本")


def require_list(record, key, where, optional=False):
    value = record.get(key, [] if optional else None)
    if not isinstance(value, list):
        raise ValueError(f"{where}.{key} 必须是数组")
    return value


def validate_evidence(record, where, required):
    evidence = require_list(record, "evidence", where)
    if required and not evidence:
        raise ValueError(f"{where}.evidence 至少需要一条原文证据")
    for index, item in enumerate(evidence, 1):
        require_text(item, ("location", "fact"), f"{where}.evidence[{index}]")


def validate_dimension_links(record, where):
    keys = require_list(record, "dimensions", where)
    if not keys or any(not isinstance(key, str) or key not in DIMENSION_TITLES for key in keys):
        raise ValueError(f"{where}.dimensions 必须列出至少一个 D01 至 D10 的关联维度")
    if len(keys) != len(set(keys)):
        raise ValueError(f"{where}.dimensions 含重复维度")


def decimal_score(value, dimension):
    if value is None:
        return None
    if type(value) in (int, float, Decimal):
        score = Decimal(str(value))
        if score.is_finite() and 1 <= score <= 5:
            rounded = score.quantize(TENTH)
            if score == rounded:
                return rounded
    raise ValueError(f"{dimension}.score 须为 1.0 至 5.0 的数值，以 0.1 为步长，待评填 null")


def validate(data, allow_fixture=False):
    require_text(data, ("mode",), "报告")
    version = data.get("schema_version", 1)
    if type(version) is not int or version not in (1, 2):
        raise ValueError("schema_version 必须是 1 或 2")
    current = version == 2
    if "fixture" in data and type(data["fixture"]) is not bool:
        raise ValueError("fixture 必须是布尔值")
    if data.get("fixture") and not allow_fixture:
        raise ValueError("虚构测试数据需显式使用 --allow-fixture")
    if data["mode"] not in ("full", "partial"):
        raise ValueError("mode 必须为 full 或 partial")
    if current or "screenplay_check" in data:
        check = data.get("screenplay_check")
        require_text(check, ("status", "basis"), "screenplay_check")
        statuses = ("screenplay", "non_screenplay") if data["mode"] == "full" else ("partial",)
        if check["status"] not in statuses:
            raise ValueError("screenplay_check.status 与报告材料的完整度不一致")
    require_text(data, ("logline", "verdict"), "报告")
    if current or "positioning" in data:
        require_text(data, ("positioning",), "报告")
    if current and data["mode"] == "full" and "core_failure" not in data:
        raise ValueError("完整稿须检查核心叙事是否有根本断裂，core_failure 无则填 null")
    failure = data.get("core_failure")
    if failure is not None:
        if data["mode"] != "full":
            raise ValueError("core_failure 只用于通读后可证实的全片诊断")
        require_text(failure, ("analysis",), "core_failure")
        validate_evidence(failure, "core_failure", required=True)

    project = data.get("project")
    require_text(project, ("title", "material"), "project")
    if data["mode"] == "partial":
        require_text(project, ("scope",), "project")
    optional = ("genre", "draft", "writer", "review_date", "scope")
    require_text(project, [key for key in optional if key in project], "project")
    require_text(data.get("conclusion"), ("assessment", "next_draft"), "conclusion")

    dimensions = data.get("dimensions")
    if not isinstance(dimensions, dict) or dimensions.keys() != DIMENSION_TITLES.keys():
        raise ValueError("dimensions 必须且只包含 D01 至 D10")
    for key, _, _, _ in DIMENSIONS:
        entry = dimensions[key]
        require_text(entry, ("analysis", "basis", "assessment") if current else ("analysis",), key)
        if not current:
            require_text(entry, [field for field in ("basis", "assessment") if field in entry], key)
        if "score" not in entry:
            raise ValueError(f"{key}.score 缺失，待评须填 null")
        score = decimal_score(entry["score"], key)
        if score is None and data["mode"] == "full":
            raise ValueError(f"{key} 待评时请使用 partial 模式")
        if score is not None or "impact" in entry:
            require_text(entry, ("impact",), key)
        validate_evidence(entry, key, required=score is not None)

    for key in ("strengths", "issues", "story_checks", "revisions"):
        entries = require_list(data, key, "报告", key == "story_checks")
        if current and key in ("strengths", "issues") and len(entries) > 3:
            raise ValueError(f"{key} 请归纳为最多三个核心主题")
        for index, item in enumerate(entries, 1):
            where = f"{key}[{index}]"
            if key == "revisions":
                require_text(item, ("title", "location", "action", "check"), where)
                if "example" in item:
                    require_text(item, ("example",), where)
            else:
                require_text(item, ("title", "analysis"), where)
            if key in ("strengths", "issues"):
                validate_evidence(item, where, required=True)
            if key != "story_checks" and (current or "dimensions" in item):
                validate_dimension_links(item, where)


def score_report(data):
    rows = []
    for key, label, short_label, weight in DIMENSIONS:
        score = decimal_score(data["dimensions"][key]["score"], key)
        points = None if score is None else score * weight / 5
        rows.append((key, label, short_label, weight, score, points))
    if data["mode"] == "partial":
        return rows, None, None
    total = sum(row[-1] for row in rows)
    band = next(label for threshold, label in BANDS if total >= threshold)
    if data.get("screenplay_check", {}).get("status") == "non_screenplay":
        band = "剧本形态尚未建立"
    elif total >= 60 and data.get("core_failure") is not None:
        band = "核心故事尚未成立"
    return rows, total, band


def register_fonts(regular, bold):
    bundled = Path(__file__).resolve().parents[1] / "assets" / "fonts"
    mac = Path("/System/Library/Fonts")
    windows = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    candidates = [
        (bundled / "YingpuSans-Regular.ttf", bundled / "YingpuSans-Bold.ttf"),
        (mac / "STHeiti Light.ttc", mac / "STHeiti Medium.ttc"),
        (windows / "msyh.ttc", windows / "msyhbd.ttc"),
        (Path("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc"), None),
        (Path("/usr/share/fonts/truetype/arphic/uming.ttc"), None),
    ]
    if regular or bold:
        candidates = [(regular or bold, bold)]
    for body_path, head_path in candidates:
        if not Path(body_path).is_file():
            continue
        if bold and not Path(bold).is_file():
            break
        try:
            pdfmetrics.registerFont(TTFont("StoryText", str(body_path)))
            title_path = head_path if head_path and head_path.is_file() else body_path
            pdfmetrics.registerFont(TTFont("StoryBold", str(title_path)))
            return
        except (OSError, TTFError) as error:
            if regular or bold:
                raise ValueError(f"无法读取指定的 TrueType 字体：{error}") from error
    raise ValueError("未找到可嵌入的中文 TrueType 字体。请通过 --font 指定中文 TTF 或 TrueType TTC。")


def check_glyphs(value, font):
    chars = pdfmetrics.getFont(font).face.charWidths
    missing = sorted({char for char in value if not char.isspace() and ord(char) not in chars})
    if missing:
        preview = " ".join(f"{char} (U+{ord(char):04X})" for char in missing[:10])
        raise ValueError(f"{font} 缺少这些字符：{preview}")


def paragraph(value, size=11, leading=19, *, strong=False, color=INK,
              align=0, after=0, keep=False):
    font = "StoryBold" if strong else "StoryText"
    check_glyphs(value, font)
    style = ParagraphStyle(
        "Story", fontName=font, fontSize=size, leading=leading, textColor=color,
        alignment=align, wordWrap="CJK", spaceAfter=after, keepWithNext=keep,
    )
    return Paragraph(escape(value, quote=False).replace("\n", "<br/>"), style)


def label(canvas, value, x, y, size=10, color=INK, strong=False, align="left"):
    font = "StoryBold" if strong else "StoryText"
    check_glyphs(value, font)
    canvas.setFont(font, size)
    canvas.setFillColor(color)
    draw = {"left": canvas.drawString, "center": canvas.drawCentredString,
            "right": canvas.drawRightString}
    draw[align](x, y, value)


def line(canvas, x, y, end_x, end_y, color=RULE, width=0.7):
    canvas.setStrokeColor(color)
    canvas.setLineWidth(width)
    canvas.line(x, y, end_x, end_y)


def cover_text(canvas, text, x, top, width, max_height, size, floor, color, strong=False):
    for font_size in range(size, floor - 1, -1):
        block = paragraph(text, font_size, font_size * 1.45, strong=strong, color=color)
        _, height = block.wrap(width, max_height)
        if height <= max_height:
            block.drawOn(canvas, x, top - height)
            return
    raise ValueError("封面信息过长，请保留原片名并精简一句话结论或材料说明")


def draw_cover(canvas, doc, data, total, band):
    project = data["project"]
    canvas.setFillColor(DARK)
    canvas.rect(0, 0, PAGE_W, PAGE_H, stroke=0, fill=1)
    canvas.setFillColor(MINT)
    canvas.rect(MARGIN, 756, 30, 3, stroke=0, fill=1)
    label(canvas, "电影剧本故事质量评估", MARGIN, 724, 16, WHITE, True)
    if data.get("fixture"):
        label(canvas, "虚构版式示例", PAGE_W - MARGIN, 724, 10, MINT, align="right")
    cover_text(canvas, f"《{project['title']}》", MARGIN - 9, 675, CONTENT + 9, 123,
               44, 23, WHITE, True)
    line(canvas, MARGIN, 529, PAGE_W - MARGIN, 529, LIGHT_RULE)

    if total is None:
        label(canvas, "阶段性诊断", MARGIN, 425, 40, WHITE, True)
        label(canvas, "现有材料范围内", MARGIN, 382, 13, MINT)
    else:
        numeral = f"{total:.1f}"
        label(canvas, numeral, MARGIN, 411, 80, WHITE, True)
        number_width = pdfmetrics.stringWidth(numeral, "StoryBold", 80)
        label(canvas, "/ 100", MARGIN + number_width + 13, 415, 22, MINT)
        label(canvas, band, MARGIN, 371, 16, MINT, True)
    line(canvas, MARGIN, 339, PAGE_W - MARGIN, 339, LIGHT_RULE)

    label(canvas, "一句话结论", MARGIN, 309, 11, MINT, True)
    cover_text(canvas, data["verdict"], MARGIN, 285, CONTENT - 12, 101, 20, 13, WHITE, True)
    line(canvas, MARGIN, 164, PAGE_W - MARGIN, 164, LIGHT_RULE)

    pairs = (("类型", "genre"), ("编剧", "writer"), ("稿次", "draft"), ("审读日期", "review_date"))
    meta = ["  ·  ".join(f"{name} {project[key]}" for name, key in pairs if key in project)]
    meta.append(f"材料 {project['material']}")
    cover_text(canvas, "\n".join(part for part in meta if part), MARGIN, 140, CONTENT, 83,
               11, 9, MINT)


def draw_body(canvas, doc, fixture):
    label(canvas, "电影剧本故事质量评估", MARGIN, PAGE_H - 36, 9, MUTED, True)
    if fixture:
        label(canvas, "虚构版式示例", PAGE_W - MARGIN, PAGE_H - 36, 9, MUTED, align="right")
    line(canvas, MARGIN, PAGE_H - 47, PAGE_W - MARGIN, PAGE_H - 47)
    line(canvas, MARGIN, 51, PAGE_W - MARGIN, 51)
    label(canvas, str(doc.page), PAGE_W - MARGIN, 33, 9, MUTED, align="right")


class Radar(Flowable):
    def __init__(self, rows, partial):
        super().__init__()
        self.rows = rows
        self.partial = partial
        self.width = CONTENT
        self.height = 177

    def draw(self):
        canvas = self.canv
        canvas.setFillColor(PAPER)
        canvas.roundRect(0, 0, self.width, self.height, 10, stroke=0, fill=1)

        cx, cy, radius = self.width / 2, self.height / 2, 59
        angles = [pi / 2 - 2 * pi * i / len(self.rows) for i in range(len(self.rows))]

        def point(angle, distance):
            return cx + cos(angle) * distance, cy + sin(angle) * distance

        def polygon(points, fill=0):
            path = canvas.beginPath()
            path.moveTo(*points[0])
            for xy in points[1:]:
                path.lineTo(*xy)
            path.close()
            canvas.drawPath(path, stroke=1, fill=fill)

        for angle in angles:
            line(canvas, cx, cy, *point(angle, radius))
        canvas.setStrokeColor(RULE)
        canvas.setLineWidth(0.7)
        for step in range(1, 6):
            polygon([point(angle, radius * step / 5) for angle in angles])

        plotted = [point(angle, radius * float(row[4]) / 5)
                   for angle, row in zip(angles, self.rows) if row[4] is not None]
        if not self.partial:
            canvas.setStrokeColor(ACCENT)
            canvas.setLineWidth(1.6)
            canvas.setFillColor(MINT)
            polygon(plotted, fill=1)
        canvas.setFillColor(ACCENT)
        for x, y in plotted:
            canvas.circle(x, y, 3, stroke=0, fill=1)

        for angle, (_, _, short, _, score, _) in zip(angles, self.rows):
            x, y = point(angle, radius + 13)
            align = "center"
            if cos(angle) > 0.1:
                align = "left"
            elif cos(angle) < -0.1:
                align = "right"
            score_text = "待评" if score is None else f"{score:.1f}"
            label(canvas, f"{short}  {score_text}", x, y - 3, 9.8, MUTED, align=align)


def score_table(rows, total, dimensions):
    table_data = [["故事维度", "权重", "原始分", "加权得分", "判断依据"]]
    for key, title, _, weight, score, points in rows:
        entry = dimensions[key]
        analysis = entry["analysis"]
        basis = entry.get("basis") or analysis.partition("。")[0].strip() or analysis
        table_data.append([title, f"{weight}%", "待评" if score is None else f"{score:.1f}",
                           "—" if points is None else f"{points:.1f}", basis])
    table_data.append(["合计", "100%", "—", "阶段性" if total is None else f"{total:.1f} / 100", ""])
    cells = [[paragraph(value, 9.6, 13, strong=i in (0, len(table_data) - 1),
                        align=TA_CENTER if 1 <= j <= 3 else 0,
                        color=MUTED if j == 4 and i else INK)
              for j, value in enumerate(row)] for i, row in enumerate(table_data)]
    table = Table(cells, colWidths=[110, 41, 43, 58, CONTENT - 252], repeatRows=1, hAlign="LEFT")
    table.setStyle(TableStyle([
        ("TOPPADDING", (0, 0), (-1, -1), 2.5), ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5),
        ("LEFTPADDING", (0, 0), (-1, -1), 6), ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ("LEFTPADDING", (3, 0), (3, -1), 4), ("RIGHTPADDING", (3, 0), (3, -1), 4),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("BACKGROUND", (0, 0), (-1, 0), PALE),
        ("ROWBACKGROUNDS", (0, 1), (-1, -2), [WHITE, PAPER]),
        ("BACKGROUND", (0, -1), (-1, -1), PALE),
        ("LINEABOVE", (0, -1), (-1, -1), 0.7, RULE),
    ]))
    return table


def section(title):
    return paragraph(title, 23, 34, strong=True, after=13, keep=True)


def heading(title):
    return paragraph(title, 13, 21, strong=True, color=ACCENT, after=4, keep=True)


def body(value):
    return paragraph(value, after=7)


def evidence_blocks(evidence, title, *, compact=False):
    if not evidence:
        return []
    leading = 15 if compact else 17
    space = 2 if compact else 4
    return [
        paragraph(title, 9.5, leading - 3, strong=True, color=MUTED, keep=True),
        *(paragraph(f"{item['location']}  |  {item['fact']}", 10, leading, color=MUTED, after=space)
          for item in evidence),
    ]


def linked_dimensions(item):
    if not item.get("dimensions"):
        return []
    names = " / ".join(DIMENSION_TITLES[key] for key in item["dimensions"])
    return [paragraph(f"关联维度  ·  {names}", 9.5, 15, color=MUTED, after=5, keep=True)]


def analysis_blocks(data, rows):
    non_screenplay = data.get("screenplay_check", {}).get("status") == "non_screenplay"
    logline_title = "材料主线" if non_screenplay else "一句话故事"
    evidence_title = "文本实例" if non_screenplay else "剧本实例"
    blocks = [
        section("核心优点与问题"),
        paragraph(f"{logline_title}  |  {data['logline']}", 10.5, 17, after=13),
    ]
    for name, key in (("核心优点", "strengths"), ("核心问题", "issues")):
        if data[key]:
            blocks.append(heading(name))
        for item in data[key]:
            blocks.append(KeepTogether([
                paragraph(item["title"], 12, 18, strong=True, after=2, keep=True),
                *linked_dimensions(item), paragraph(item["analysis"], 11, 17, after=4),
                *evidence_blocks(item["evidence"], evidence_title, compact=True),
            ]))
            blocks.append(Spacer(1, 8))
    if not data["strengths"] and not data["issues"]:
        blocks.append(body("本次材料仅支持分项观察，具体判断见下文。"))

    if data.get("story_checks"):
        blocks.append(heading("关键情节核查"))
        for item in data["story_checks"]:
            blocks.append(body(f"{item['title']}  |  {item['analysis']}"))

    blocks.extend([CondPageBreak(220), section("逐项诊断")])
    for key, title, _, weight, score, _ in rows:
        entry = data["dimensions"][key]
        score_text = "待评" if score is None else f"{score:.1f} / 5"
        assessment = entry.get("assessment", entry["analysis"])
        item = [
            heading(f"{title}     {score_text}  ·  权重 {weight}%"),
            paragraph(assessment, strong=True, after=7),
            *evidence_blocks(entry["evidence"], evidence_title),
        ]
        if "assessment" in entry:
            item.append(body(entry["analysis"]))
        if entry.get("impact"):
            item.append(body(f"体验影响  |  {entry['impact']}"))
        blocks.append(KeepTogether(item))
        blocks.append(Spacer(1, 14))

    if data["revisions"]:
        blocks.append(CondPageBreak(400 if len(data["revisions"]) > 1 else 220))
        blocks.append(section("核心修改意见"))
        for index, item in enumerate(data["revisions"], 1):
            direction = [heading(f"{index:02}  {item['title']}"), *linked_dimensions(item),
                         body(item["action"]),
                         paragraph(f"改动落点  |  {item['location']}", 10, 16,
                                   color=MUTED, after=4)]
            if item.get("example"):
                direction.append(body(f"写法示例  |  {item['example']}"))
            direction.append(body(f"下一稿复核  |  {item['check']}"))
            blocks.append(KeepTogether(direction))
            blocks.append(Spacer(1, 8))
    blocks.append(section("评估结论"))
    if "positioning" in data:
        blocks.append(body(data["conclusion"]["assessment"]))
    blocks.append(body(f"下一稿重点  |  {data['conclusion']['next_draft']}"))
    return blocks


def render(data, output):
    rows, total, band = score_report(data)
    cover_frame = Frame(MARGIN, 62, CONTENT, PAGE_H - 127, id="cover-frame",
                        leftPadding=0, rightPadding=0, bottomPadding=0, topPadding=0)
    body_frame = Frame(MARGIN, 65, CONTENT, PAGE_H - 128, id="body-frame",
                      leftPadding=0, rightPadding=0, bottomPadding=0, topPadding=0)
    title = f"{data['project']['title']} | 电影剧本故事质量评估"
    document = BaseDocTemplate(output, pagesize=A4, title=title,
                               subject="电影剧本故事质量评估")
    document.addPageTemplates([
        PageTemplate(id="cover", frames=[cover_frame],
                     onPage=lambda canvas, doc: draw_cover(canvas, doc, data, total, band)),
        PageTemplate(id="body", frames=[body_frame],
                     onPage=lambda canvas, doc: draw_body(canvas, doc, data.get("fixture"))),
    ])
    overview_title = "阶段性分项评分"
    caption = "雷达图上的点表示已评维度的局部原始分。"
    table_note = [
        Spacer(1, 7),
        paragraph("表中分数仅适用于本次审读范围。全片总分待全文复核。", 9.5, 15,
                  color=MUTED, after=12),
    ]
    if total is not None:
        overview_title = "分项评分总览"
        caption = "原始分 1.0–5.0。加权分 = 原始分 ÷ 5 × 权重点。总分为加权分之和。"
        table_note = [Spacer(1, 14)]
    positioning = data.get("positioning", data["conclusion"]["assessment"])
    positioning_blocks = [heading("剧本定位"), body(positioning)]
    if total is None:
        positioning_blocks.append(paragraph(data["project"]["scope"], 9.5, 15, color=MUTED))
    overview = [
        Spacer(1, 1), NextPageTemplate("body"), PageBreak(), section(overview_title),
        Radar(rows, partial=total is None), Spacer(1, 9),
        paragraph(caption, 9.5, 15, color=MUTED, after=11),
        score_table(rows, total, data["dimensions"]), *table_note,
        KeepTogether(positioning_blocks),
        Spacer(1, 13), CondPageBreak(250),
    ]
    document.build(overview + analysis_blocks(data, rows))
    return document.page


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--font", type=Path, help="中文 TTF 或 TrueType TTC")
    parser.add_argument("--bold-font", type=Path)
    parser.add_argument("--manifest", type=Path, help="新的交付清单路径，默认 <PDF文件名>.manifest.json")
    parser.add_argument("--allow-fixture", action="store_true")
    args = parser.parse_args()

    try:
        if args.input.resolve() == args.output.resolve() or args.output.suffix.lower() != ".pdf":
            raise ValueError("输出应为独立的 .pdf 文件")
        manifest_path = args.manifest or args.output.with_suffix(".manifest.json")
        if (manifest_path.suffix.lower() != ".json"
                or manifest_path.resolve() in (args.input.resolve(), args.output.resolve())):
            raise ValueError("交付清单应为独立的 .json 文件，不能覆盖报告输入")
        if args.output.exists() or manifest_path.exists():
            raise ValueError("输出或交付清单位置已有文件，请选择新的文件名")
        data = json.loads(args.input.read_text(encoding="utf-8"), parse_float=Decimal)
        validate(data, args.allow_fixture)
        register_fonts(args.font, args.bold_font)
        # ReportLab's defaults omit several common Chinese sentence marks.
        textsplit.ALL_CANNOT_START += "，；：！？）》〉”’"
        buffer = BytesIO()
        pages = render(data, buffer)
        _, total, band = score_report(data)
        files = [{"path": str(args.output.resolve())}]
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("xb") as output:
            output.write(buffer.getbuffer())
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        with manifest_path.open("x", encoding="utf-8") as manifest:
            json.dump({"version": 1, "files": files}, manifest, ensure_ascii=False, indent=2)
            manifest.write("\n")
    except (ValueError, OSError, LayoutError) as error:
        parser.exit(2, f"生成报告失败：{error}\n")
    print(json.dumps({
        "status": "succeeded", "path": str(args.output.resolve()), "pages": pages,
        "mode": data["mode"], "total_score": f"{total:.1f}" if total is not None else None,
        "grade": band, "manifest_path": str(manifest_path.resolve()), "files": files,
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
