from html import escape
from pathlib import Path

from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Paragraph, Spacer


ASSETS = Path(__file__).resolve().parent.parent / "assets"
PAGE_WIDTH, PAGE_HEIGHT = A4
MARGIN = 45
CONTENT_WIDTH = PAGE_WIDTH - 2 * MARGIN
INK = "#14253B"
SLATE = "#31465D"
MUTED = "#536A81"
LINE = "#D9E4EF"
BLUE = "#205EAC"
TEAL = "#007F8D"
BLUE_FILL = "#2E78DA"
TEAL_FILL = "#15A6B1"
LIGHT_BLUE = "#EFF5FF"
LIGHT_TEAL = "#EAF8F9"
REGULAR = "YingpuSans"
BOLD = "YingpuSansBold"
COVER = "YingpuCover"

def load_fonts():
    font_dir = ASSETS / "fonts"
    for name, filename in (
        (REGULAR, "YingpuSans-Regular.ttf"),
        (BOLD, "YingpuSans-Bold.ttf"),
        (COVER, "YingpuCover-Bold.ttf"),
    ):
        if name not in pdfmetrics.getRegisteredFontNames():
            pdfmetrics.registerFont(TTFont(name, str(font_dir / filename)))


def p(value, role="body"):
    styles = {
        "heading": (BOLD, 32, 37, INK, 7, True),
        "subtitle": (REGULAR, 10.6, 16, MUTED, 3, True),
        "section": (BOLD, 14, 19, INK, 5, True),
        "body": (REGULAR, 10.6, 16, SLATE, 5, False),
        "small": (REGULAR, 9.3, 14, MUTED, 3, False),
        "bold": (BOLD, 10.6, 16, INK, 3, False),
        "label": (BOLD, 9.8, 14, BLUE, 3, False),
        "table": (REGULAR, 9.2, 13.3, SLATE, 0, False),
    }
    font, size, leading, color, after, keep = styles[role]
    style = ParagraphStyle(
        role, fontName=font, fontSize=size, leading=leading, textColor=HexColor(color),
        wordWrap="CJK", spaceAfter=after, keepWithNext=keep,
    )
    return Paragraph(escape(str(value)).replace("\n", "<br/>"), style)


def heading(title, subtitle=""):
    parts = [p(title, "heading")]
    if subtitle:
        parts.append(p(subtitle, "subtitle"))
    parts.append(Spacer(1, 12))
    return parts


def display_title(value):
    if value.startswith("《") and value.endswith("》"):
        return value
    return f"《{value}》"


def labels(canvas, value, x, y, size, font=REGULAR, color=INK, align="left"):
    canvas.setFont(font, size)
    canvas.setFillColor(HexColor(color))
    draw = {"left": canvas.drawString, "right": canvas.drawRightString,
            "center": canvas.drawCentredString}
    draw[align](x, y, str(value))


def fixed_line(canvas, value, x, y, max_width, size, minimum, font, color=INK, align="left"):
    measured = pdfmetrics.stringWidth(value, font, size)
    if measured > max_width:
        size = max(minimum, size * max_width / measured)
    if pdfmetrics.stringWidth(value, font, size) > max_width:
        while value and pdfmetrics.stringWidth(value + "…", font, size) > max_width:
            value = value[:-1]
        value += "…"
    labels(canvas, value, x, y, size, font, color, align)


def inner_chrome(canvas, doc):
    canvas.saveState()
    canvas.drawImage(str(ASSETS / "logo.png"), MARGIN, 792, 63, 63 * 390 / 1026, mask="auto")
    canvas.setStrokeColor(HexColor(LINE))
    canvas.setLineWidth(0.6)
    canvas.line(119, 793, 119, 814)
    labels(canvas, "影谱剧本评估agent", 130, 800, 10.7, BOLD)
    right = PAGE_WIDTH - MARGIN
    fixed_line(canvas, display_title(doc.project_title), right, 800, 253, 10.4, 8.5,
               BOLD, align="right")
    canvas.line(MARGIN, 777, right, 777)
    for x, w, color in ((MARGIN, 25, BLUE_FILL), (MARGIN + 26.5, 12, TEAL_FILL)):
        canvas.setFillColor(HexColor(color))
        canvas.rect(x, 776.3, w, 1.8, stroke=0, fill=1)
    canvas.line(MARGIN, 54, right, 54)
    labels(canvas, "影谱 AI · 评估结果仅供参考", MARGIN, 34, 9.1, REGULAR, MUTED)
    labels(canvas, f"{doc.page:02}", right, 34, 10.5, "Helvetica-Bold", BLUE, "right")
    canvas.restoreState()
