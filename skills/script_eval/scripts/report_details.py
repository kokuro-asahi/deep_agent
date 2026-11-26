"""Detailed sections for the Yingpu PDF assessment report."""

from html import escape

from reportlab.lib.colors import HexColor
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.styles import ParagraphStyle
from reportlab.platypus import KeepTogether, PageBreak, Paragraph, Spacer, Table, TableStyle

from report_common import (
    BLUE,
    BLUE_FILL,
    BOLD,
    CONTENT_WIDTH,
    INK,
    LIGHT_BLUE,
    LIGHT_TEAL,
    LINE,
    MUTED,
    REGULAR,
    TEAL,
    heading,
    p,
)


def _label(value, *, size=11, color=INK, bold=True, center=False):
    style = ParagraphStyle(
        "detail label",
        fontName=BOLD if bold else REGULAR,
        fontSize=size,
        leading=size + 4,
        wordWrap="CJK",
        textColor=HexColor(color),
    )
    if center:
        style.alignment = TA_CENTER
    return Paragraph(escape(str(value)), style)


def _table(rows, widths, commands=(), *, repeat=0, padding=8, gap=0):
    table = Table(
        rows,
        colWidths=widths,
        repeatRows=repeat,
        splitByRow=1,
        splitInRow=1,
        hAlign="LEFT",
        spaceAfter=gap,
    )
    table.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), padding),
        ("RIGHTPADDING", (0, 0), (-1, -1), padding),
        ("TOPPADDING", (0, 0), (-1, -1), padding),
        ("BOTTOMPADDING", (0, 0), (-1, -1), padding),
        *commands,
    ]))
    return table


def _section(story, title, content):
    story.append(KeepTogether([_label(title, size=13, color=TEAL), Spacer(1, 4), content]))


def _add_score_table(story, report):
    story.extend(heading("十项评分明细", "各维度满分 10 分。审查风险反向计分，分数越高，稿面可见风险越低。"))
    bottom_line = report["bottom_line"]
    if bottom_line:
        finding = f"体裁底线 · {bottom_line['form']}　　故事底线 · {bottom_line['story']}"
        notes = [finding, bottom_line["basis"]]
        dimensions_by_limit = {}
        for dimension, limit in report["score_caps"].items():
            dimensions_by_limit.setdefault(limit, []).append(dimension)
        for limit, dimensions in sorted(dimensions_by_limit.items()):
            notes.append(f"{limit} 分上限 · {'、'.join(dimensions)}")
        _section(story, "底线判定", p("\n".join(notes)))
        story.append(Spacer(1, 8))
    judges = report["judges"]
    roles = [judge["role"] for judge in judges]
    rows = [[
        _label("评分维度", color="#FFFFFF"),
        *[_label(role, size=9, color="#FFFFFF", center=True) for role in roles],
        _label("均分", size=9, color="#FFFFFF", center=True),
    ]]
    commands = [("BACKGROUND", (0, 0), (-1, 0), HexColor(BLUE_FILL))]
    groups = {0: "剧作本体", 7: "稿面风险", 8: "附加分"}
    for index, row in enumerate(report["dimension_rows"]):
        if index in groups:
            row_index = len(rows)
            rows.append([_label(groups[index], size=10, color=TEAL)] + [""] * 7)
            commands.extend([
                ("SPAN", (0, row_index), (-1, row_index)),
                ("BACKGROUND", (0, row_index), (-1, row_index), HexColor(LIGHT_TEAL)),
            ])
        row_index = len(rows)
        if index % 2:
            commands.append(("BACKGROUND", (0, row_index), (-1, row_index), HexColor(LIGHT_BLUE)))
        rows.append([
            _label(row["name"], size=9, bold=False),
            *[_label(score, size=10, bold=False, center=True) for score in row["scores"]],
            _label(row["average"], size=10, color=BLUE, center=True),
        ])

    summary_start = len(rows)
    for total_title, judge_key, report_key in (
        ("剧作本体分 / 70", "body_score", "body_score"),
        ("综合分 / 100", "overall_score", "overall_score"),
    ):
        rows.append([
            _label(total_title, size=10, color=BLUE),
            *[_label(judge[judge_key], size=10, color=BLUE, center=True) for judge in judges],
            _label(report[report_key], size=10, color=BLUE, center=True),
        ])
    commands.extend([
        ("BACKGROUND", (0, summary_start), (-1, -1), HexColor(LIGHT_BLUE)),
        ("LINEABOVE", (0, summary_start), (-1, summary_start), 0.5, HexColor(LINE)),
    ])
    label_width, average_width = 123, 46
    score_width = (CONTENT_WIDTH - label_width - average_width) / 6
    story.append(_table(rows, [label_width] + [score_width] * 6 + [average_width], commands, repeat=1, padding=6))


def _add_score_reasons(story, report):
    story.extend(heading("打分细则", "六席逐项评分依据"))
    dimension_width, score_width = 116, 40
    widths = [dimension_width, score_width, CONTENT_WIDTH - dimension_width - score_width]
    commands = [
        ("SPAN", (0, 0), (-1, 0)),
        ("BACKGROUND", (0, 0), (-1, 0), HexColor(LIGHT_TEAL)),
        ("BACKGROUND", (0, 1), (-1, 1), HexColor(BLUE_FILL)),
        ("ROWBACKGROUNDS", (0, 2), (-1, -1), [HexColor("#FFFFFF"), HexColor(LIGHT_BLUE)]),
        ("VALIGN", (0, 2), (-1, -1), "TOP"),
    ]
    for judge in report["judges"]:
        rows = [
            [_label(judge["role"], color=TEAL), "", ""],
            [_label("评分维度", size=9, color="#FFFFFF"),
             _label("得分", size=9, color="#FFFFFF", center=True),
             _label("评分依据", size=9, color="#FFFFFF")],
        ]
        for dimension, reason in judge["score_reasons"].items():
            rows.append([
                _label(dimension, size=9, bold=False),
                _label(judge["evaluation_scores"][dimension], size=10, color=BLUE, center=True),
                p(reason, "table"),
            ])
        story.append(_table(rows, widths, commands, repeat=2, padding=6, gap=11))


def _add_consensus(story, report):
    story.append(p("评委团综合意见", "section"))
    for title, key in (("共识性优势", "strengths"), ("共识性问题", "issues")):
        label = _label(title, size=11, color=TEAL)
        label.keepWithNext = True
        story.append(label)
        for item in report[key]:
            bullet = p(item)
            bullet.style.leftIndent = 13
            bullet.style.bulletIndent = 2
            bullet.style.bulletFontName = REGULAR
            bullet.style.bulletFontSize = 8
            bullet.style.bulletColor = HexColor(TEAL)
            bullet.bulletText = "•"
            story.append(bullet)
        story.append(Spacer(1, 7))


def _add_opinions(story, report):
    story.extend(heading("项目定位与六席意见", "项目开发方向与各评委的核心判断"))
    positioning = [_label("项目定位", size=11, color=BLUE), Spacer(1, 4), p(report["positioning"])]
    story.append(_table([[positioning]],
                        [CONTENT_WIDTH], [("BACKGROUND", (0, 0), (-1, -1), HexColor(LIGHT_BLUE))],
                        padding=11, gap=10))

    if report["ip_note"]:
        story.extend([p("改编 IP 备注", "label"), p(report["ip_note"]), Spacer(1, 8)])
    _add_consensus(story, report)
    story.append(p("六席详细意见", "section"))
    cards = []
    gutter = 12
    half_width = (CONTENT_WIDTH - gutter) / 2
    for judge in report["judges"]:
        role = _label(f"{judge['role']}　{judge['overall_score']} 分", size=11, color=BLUE)
        cards.append([role, Spacer(1, 5), p(judge["opinion"])])

    use_grid = all(card[-1].wrap(half_width - 22, 180)[1] <= 130 for card in cards)
    if use_grid:
        rows = [[cards[index], "", cards[index + 1]] for index in range(0, len(cards), 2)]
        widths = [half_width, gutter, half_width]
        backgrounds = [
            ("BACKGROUND", (0, 0), (0, 0), HexColor(LIGHT_BLUE)),
            ("BACKGROUND", (2, 0), (2, 0), HexColor(LIGHT_BLUE)),
        ]
    else:
        rows = [[card] for card in cards]
        widths = [CONTENT_WIDTH]
        backgrounds = [("BACKGROUND", (0, 0), (-1, -1), HexColor(LIGHT_BLUE))]
    for row in rows:
        story.append(_table([row], widths, [("VALIGN", (0, 0), (-1, -1), "TOP"), *backgrounds], padding=11, gap=10))


def _add_revision_plan(story, report):
    story.extend(heading("优化与改写建议"))
    plan = report["revision_plan"]
    if plan["overall"]:
        _section(story, "整体改稿方向", p(plan["overall"]))
        story.append(Spacer(1, 10))
    story.append(p("逐项改写建议", "section"))
    fields = (
        ("改稿位置", "location"),
        ("现稿问题", "problem"),
        ("具体改法", "rewrite"),
        ("验收要点", "check"),
    )
    for item in plan["items"]:
        rows = [[_label(item["title"], color=BLUE), ""]]
        for label, key in fields:
            if key in item:
                rows.append([_label(label, size=10, color=TEAL), p(item[key])])
        story.append(_table(rows, [82, CONTENT_WIDTH - 82], [
            ("SPAN", (0, 0), (-1, 0)),
            ("BACKGROUND", (0, 0), (-1, 0), HexColor(LIGHT_BLUE)),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [HexColor(LIGHT_TEAL), HexColor("#FFFFFF")]),
            ("VALIGN", (0, 1), (-1, -1), "TOP"),
        ], repeat=1, gap=13, padding=9))


def _add_chief_notes(story, report):
    story.extend(heading("主评决议与复评门槛", "稿件达标与项目立项分别判断。"))
    gutter = 12
    half_width = (CONTENT_WIDTH - gutter) / 2
    cards = [
        [_label("是否继续开发", color=BLUE), Spacer(1, 6), p(report["development"])],
        [_label("现阶段能否立项", color=TEAL), Spacer(1, 6), p(report["greenlight"])],
    ]
    story.append(_table([[cards[0], "", cards[1]]], [half_width, gutter, half_width], [
        ("BACKGROUND", (0, 0), (0, 0), HexColor(LIGHT_BLUE)),
        ("BACKGROUND", (2, 0), (2, 0), HexColor(LIGHT_TEAL)),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
    ], padding=11, gap=13))
    story.extend([p("综合评估结论", "section"), p(report["summary"]), Spacer(1, 9)])
    _section(story, "综合判断", p(report["chief_judgment"]))
    for title, key in (
        ("下一稿的修改优先级", "priorities"),
        ("满足以下条件后复评", "reevaluation"),
        ("定稿前应核对的风险", "risks"),
    ):
        if not report[key]:
            continue
        story.append(Spacer(1, 11))
        first_item, *remaining = report[key]
        _section(story, title, p(f"1. {first_item}"))
        for index, item in enumerate(remaining, start=2):
            story.append(Spacer(1, 6))
            story.append(p(f"{index}. {item}"))


def add_details(story, report):
    """Append the detailed tables and assessments after the overview."""
    _add_score_table(story, report)
    sections = [_add_opinions]
    if "score_reasons" in report["judges"][0]:
        sections.insert(0, _add_score_reasons)
    if report["revision_plan"]:
        sections.append(_add_revision_plan)
    sections.append(_add_chief_notes)
    for section in sections:
        story.append(PageBreak())
        section(story, report)
