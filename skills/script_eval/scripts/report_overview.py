"""First report page: score cards, short judgments and seat scores."""

from html import escape

from reportlab.lib.colors import HexColor
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.platypus import Flowable, Paragraph, Spacer, Table, TableStyle

from report_avatars import JudgeAvatar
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
    SLATE,
    TEAL,
    TEAL_FILL,
    p,
)

_TITLE_STYLE = ParagraphStyle(
    "OverviewSection",
    fontName=BOLD,
    fontSize=16,
    leading=20,
    textColor=HexColor(INK),
    spaceAfter=7,
    keepWithNext=True,
    wordWrap="CJK",
)
_OPINION_STYLE = ParagraphStyle(
    "SeatOpinion",
    fontName=REGULAR,
    fontSize=9.5,
    leading=13.3,
    textColor=HexColor(SLATE),
    wordWrap="CJK",
    allowWidows=0,
    allowOrphans=0,
)
_ROLE_STYLE = ParagraphStyle(
    "SeatRole",
    fontName=BOLD,
    fontSize=10,
    leading=12.2,
    textColor=HexColor(BLUE),
    spaceAfter=2,
    keepWithNext=True,
    wordWrap="CJK",
)
_META_STYLE = ParagraphStyle(
    "OverviewMetadata",
    fontName=REGULAR,
    fontSize=10.5,
    leading=15,
    textColor=HexColor(MUTED),
    wordWrap="CJK",
)


def _section_title(value):
    return Paragraph(escape(value), _TITLE_STYLE)


def _text(canvas, text, x, y, font, size, color, align="left"):
    canvas.setFillColor(HexColor(color))
    canvas.setFont(font, size)
    draw = {
        "left": canvas.drawString,
        "center": canvas.drawCentredString,
        "right": canvas.drawRightString,
    }
    draw[align](x, y, str(text))


def _rounded(canvas, x, y, width, height, radius, color):
    if width > 0:
        canvas.setFillColor(HexColor(color))
        canvas.roundRect(x, y, width, height, radius, fill=1, stroke=0)


def _line(canvas, x1, y1, x2, y2, color, thickness=0.6):
    canvas.saveState()
    canvas.setStrokeColor(HexColor(color))
    canvas.setLineWidth(thickness)
    canvas.line(x1, y1, x2, y2)
    canvas.restoreState()


def _dot(canvas, x, y, radius, color):
    canvas.setFillColor(HexColor(color))
    canvas.circle(x, y, radius, fill=1, stroke=0)


class OverviewTitle(Flowable):
    """Set the grade at the right without wrapping across the section name."""

    def __init__(self, report):
        super().__init__()
        self.grade = report["grade"]
        metadata = [report["material_type"]]
        if report.get("material_version"):
            metadata.append(report["material_version"])
        metadata.append(f"评估日期 {report['evaluation_date']}")
        self.metadata = Paragraph(escape("  ·  ".join(metadata)), _META_STYLE)

    def wrap(self, available_width, available_height):
        self.width = available_width
        _, metadata_height = self.metadata.wrap(available_width, available_height)
        self.height = 51 + metadata_height
        return self.width, self.height

    def draw(self):
        canvas = self.canv
        title_y = self.height - 34
        _text(canvas, "综合评估", 0, title_y, BOLD, 34, INK)
        badge_width = 103
        badge_x = self.width - badge_width
        badge_y = title_y + 1
        _rounded(canvas, badge_x, badge_y, badge_width, 25, 4, LIGHT_TEAL)
        _text(canvas, "达标结论", badge_x - 12, badge_y + 8, BOLD, 10.7, MUTED, "right")
        _text(canvas, self.grade, badge_x + badge_width / 2, badge_y + 8, BOLD, 11, TEAL, "center")
        self.metadata.drawOn(canvas, 0, 2)


class ScoreCards(Flowable):
    def __init__(self, report):
        super().__init__()
        self.body_score = report["body_score"]
        self.body_pass_min = report["body_pass_min"]
        self.overall_score = report["overall_score"]
        self.height = 103

    def wrap(self, available_width, available_height):
        self.width = available_width
        return self.width, self.height

    def _card(self, x, width, title, score, maximum, caption, tint, color, progress):
        canvas = self.canv
        _rounded(canvas, x, 0, width, self.height, 7, tint)
        _text(canvas, title, x + 17, 80, BOLD, 12, color)
        _text(canvas, score, x + 15, 37, "Helvetica-Bold", 40, color)
        number_width = stringWidth(str(score), "Helvetica-Bold", 40)
        _text(canvas, f"/ {maximum}", x + 24 + number_width, 41, "Helvetica", 12.5, MUTED)
        _text(canvas, caption, x + 17, 21, REGULAR, 9, MUTED)
        rail_width = width - 34
        _rounded(canvas, x + 17, 8, rail_width, 3.8, 1.8, "#D1E2EE")
        _rounded(canvas, x + 17, 8, rail_width * float(score) / maximum, 3.8, 1.8, progress)

    def draw(self):
        gap = 14
        width = (self.width - gap) / 2
        self._card(0, width, "剧作本体分", self.body_score, 70,
                   f"7 项剧作维度 · 达标门槛 {self.body_pass_min} / 70", LIGHT_BLUE, BLUE, BLUE_FILL)
        self._card(width + gap, width, "综合分", self.overall_score, 100,
                   "项目综合评分 · 剧作、稿面风险及附加分", LIGHT_TEAL, TEAL, TEAL_FILL)


class ReviewerAvatar(Flowable):
    def __init__(self):
        super().__init__()
        self.width = 47
        self.height = 47

    def draw(self):
        canvas = self.canv
        x, y = 23.5, 23.5
        _dot(canvas, x, y, 23, "#E2EDFF")
        _line(canvas, x, y + 10, x, y + 15, BLUE, 1.2)
        _dot(canvas, x, y + 16, 2.6, TEAL_FILL)
        _rounded(canvas, x - 16, y - 6.2, 32, 9, 4.5, "#93C8FB")
        canvas.setFillColor(HexColor("#FFFFFF"))
        canvas.setStrokeColor(HexColor("#86AFE2"))
        canvas.setLineWidth(0.75)
        canvas.roundRect(x - 13.7, y - 10.5, 27.4, 21, 6, fill=1, stroke=1)
        for offset in (-1, 1):
            _dot(canvas, x + offset * 4.5, y + 1.4, 1.55, BLUE)
            _dot(canvas, x + offset * 8.2, y - 2.3, 1.35, "#EDB6CD")
        canvas.setStrokeColor(HexColor(BLUE))
        canvas.setLineWidth(0.9)
        smile = canvas.beginPath()
        smile.moveTo(x - 2.1, y - 3)
        smile.curveTo(x - 1.2, y - 5.1, x + 1.2, y - 5.1, x + 2.1, y - 3)
        canvas.drawPath(smile)


def _chief_card(summary):
    table = Table(
        [[ReviewerAvatar(), [_section_title("一句话总评"), p(summary)]]],
        colWidths=[74, CONTENT_WIDTH - 74],
        minRowHeights=[80],
        splitByRow=1,
        splitInRow=1,
        cornerRadii=[8, 8, 8, 8],
    )
    table.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("BACKGROUND", (0, 0), (-1, -1), HexColor("#F4F8FF")),
        ("BOX", (0, 0), (-1, -1), 0.7, HexColor("#DCE8F7")),
        ("TOPPADDING", (0, 0), (-1, -1), 11),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 11),
        ("LEFTPADDING", (0, 0), (0, 0), 14),
        ("LEFTPADDING", (1, 0), (1, 0), 0),
        ("RIGHTPADDING", (1, 0), (1, 0), 16),
    ]))
    return table


class SeatsChart(Flowable):
    """Keep the axis and six raw seat totals in the same block."""

    def __init__(self, report):
        super().__init__()
        self.judges = report["judges"]
        self.risk_score = report["risk_score"]
        self.risk_pass_min = report["risk_pass_min"]
        self.height = 125

    def wrap(self, available_width, available_height):
        self.width = available_width
        return self.width, self.height

    def draw(self):
        canvas = self.canv
        title_y = 104
        _text(canvas, "六席评分", 0, title_y, BOLD, 16, INK)
        _text(canvas, "综合分 / 100", self.width, title_y, REGULAR, 9.7, MUTED, "right")
        risk_caption = f"稿面风险 {self.risk_score} / 10 · 达标门槛 {self.risk_pass_min} / 10"
        _text(canvas, risk_caption, self.width / 2, title_y, REGULAR, 9, TEAL, "center")

        chart_x = 110
        chart_width = self.width - chart_x - 44
        chart_bottom, chart_top = 13, 90
        for value in (0, 25, 50, 75, 100):
            x = chart_x + chart_width * value / 100
            _line(canvas, x, chart_bottom, x, chart_top, LINE, 0.65)
            _text(canvas, value, x, 2, "Helvetica", 8.4, MUTED, "center")
        for index, judge in enumerate(self.judges):
            y = 84 - 13 * index
            value = judge["overall_score"]
            _text(canvas, judge["role"], 0, y - 3, BOLD, 9.6, INK)
            _rounded(canvas, chart_x, y - 3.5, chart_width * value / 100, 7, 3.5, BLUE_FILL)
            _text(canvas, value, self.width, y - 3, "Helvetica-Bold", 10.6, INK, "right")


def _opinion_cell(judge):
    return [
        Paragraph(escape(judge["role"]), _ROLE_STYLE),
        Paragraph(escape(judge["one_line_opinion"]).replace("\n", "<br/>"), _OPINION_STYLE),
    ]


def _opinion_pair(left, right):
    gap = 12
    avatar_width = 44
    opinion_width = (CONTENT_WIDTH - gap) / 2 - avatar_width
    table = Table(
        [[JudgeAvatar(left["role"], size=35), _opinion_cell(left), "",
          JudgeAvatar(right["role"], size=35), _opinion_cell(right)]],
        colWidths=[avatar_width, opinion_width, gap, avatar_width, opinion_width],
        minRowHeights=[51],
        splitByRow=1,
        splitInRow=1,
    )
    style = [
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 7),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
    ]
    for avatar_column, content_column, color in (
        (0, 1, LIGHT_BLUE),
        (3, 4, LIGHT_TEAL),
    ):
        style.extend([
            ("BACKGROUND", (avatar_column, 0), (content_column, 0), HexColor(color)),
            ("LEFTPADDING", (avatar_column, 0), (avatar_column, 0), 6),
            ("RIGHTPADDING", (content_column, 0), (content_column, 0), 7),
        ])
    table.setStyle(TableStyle(style))
    return table


def add_overview(story, report):
    """Append the overview with the chief and each seat's one-sentence judgment."""
    story.extend([
        OverviewTitle(report),
        Spacer(1, 8),
        ScoreCards(report),
        Spacer(1, 11),
        _chief_card(report["one_line_summary"]),
        Spacer(1, 4),
        SeatsChart(report),
        Spacer(1, 8),
        _section_title("六席一句话意见"),
    ])
    judges = report["judges"]
    for index in range(0, len(judges), 2):
        if index:
            story.append(Spacer(1, 7))
        story.append(_opinion_pair(*judges[index:index + 2]))
