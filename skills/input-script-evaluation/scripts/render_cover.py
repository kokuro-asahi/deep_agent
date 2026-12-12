"""Render the Yingpu v2.2 cover over the bundled PDF background."""
from html import escape
from io import BytesIO
from pathlib import Path
import re

from pypdf import PdfReader, PdfWriter
from reportlab.lib import textsplit
from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import Paragraph
from reportlab.platypus import paragraph as paragraph_module


ASSETS = Path(__file__).resolve().parent.parent / "assets"
REGULAR = "YingpuCover-Sans-Regular"
BOLD = "YingpuCover-Sans-Bold"
SERIF = "YingpuCover-Serif-Bold"

INK = "#14253B"
HEADING = "#151B23"
MUTED = "#536A81"
BLUE = "#1F5693"
FOOTER = "#EFF5F9"

GRADE_COLORS = {
    "S 档": "#007F8D",
    "A 档": "#205EAC",
    "B 档": "#2E78DA",
    "C 档": "#C27803",
    "D 档": "#B83B2E",
    "待定": "#647B93",
}

CJK_NO_START = "，。、：；？！》〉”’〗｝…—·」』）】"


class ChineseBodyParagraph(Paragraph):
    """Paragraph subclass enforcing strict Chinese line-start punctuation rules."""

    def breakLinesCJK(self, max_widths):
        plain = textsplit.ALL_CANNOT_START
        rich = paragraph_module.ALL_CANNOT_START
        textsplit.ALL_CANNOT_START = plain + CJK_NO_START
        paragraph_module.ALL_CANNOT_START = rich + CJK_NO_START
        try:
            return super().breakLinesCJK(max_widths)
        finally:
            textsplit.ALL_CANNOT_START = plain
            paragraph_module.ALL_CANNOT_START = rich


def _load_fonts() -> None:
    for alias, filename in (
        (REGULAR, "YingpuSans-Regular.ttf"),
        (BOLD, "YingpuSans-Bold.ttf"),
        (SERIF, "YingpuCover-Bold.ttf"),
    ):
        if alias not in pdfmetrics.getRegisteredFontNames():
            pdfmetrics.registerFont(TTFont(alias, str(ASSETS / "fonts" / filename)))
    pdfmetrics.registerFontFamily(REGULAR, normal=REGULAR, bold=BOLD, italic=REGULAR, boldItalic=BOLD)


def _text(canvas, value, x, y, size, font=REGULAR, color=INK, *, right=False):
    canvas.setFont(font, size)
    canvas.setFillColor(HexColor(color))
    if right:
        canvas.drawRightString(x, y, str(value))
    else:
        canvas.drawString(x, y, str(value))


def _format_inline_bold(value: str) -> str:
    pieces = re.split(r"\*\*(.+?)\*\*", value, flags=re.S)
    return "".join(
        escape(part) if index % 2 == 0 else f"<b>{escape(part)}</b>"
        for index, part in enumerate(pieces)
    )


def _fit_paragraph(
    canvas, value, x, top, width, height, sizes, font, color, field,
    *, first_line_indent=0, leading_ratio=1.36, allow_bold=False,
):
    markup = _format_inline_bold(value) if allow_bold else escape(value)
    for size in sizes:
        style = ParagraphStyle(
            field,
            fontName=font,
            fontSize=size,
            leading=size * leading_ratio,
            textColor=HexColor(color),
            wordWrap="CJK",
            firstLineIndent=first_line_indent,
        )
        block = ChineseBodyParagraph(markup, style)
        _, block_height = block.wrap(width, height)
        if block_height <= height:
            block.drawOn(canvas, x, top - block_height)
            return block_height
    raise ValueError(f"{field}超出封面排版空间，请适当精简字数")


def _clear_retired_badge(page):
    """Suppress only the legacy badge fill in cover-background.pdf, preserving rules and paper."""
    contents = page.get_contents()
    operations = contents.operations
    for index, (operands, operator) in enumerate(operations):
        if operator == b"m" and tuple(operands) == (129.5, 274):
            for end in range(index + 1, len(operations)):
                if operations[end][1] == b"f*":
                    operations[end] = ([], b"n")
                    contents.operations = operations
                    page.replace_contents(contents)
                    return


def render_cover(
    title: str,
    total: int | None,
    grade_code: str,
    grade_tagline: str,
    overall_eval: str,
    output: Path,
) -> Path:
    """Write one searchable A4 v2.2 cover over the bundled Yingpu background."""
    if total is not None and (type(total) is not int or not 0 <= total <= 100):
        raise ValueError("总分须为 0–100 的整数，或留空待定")

    project_title = " ".join(title.split())
    if not project_title:
        raise ValueError("项目名不能为空")
    if not (project_title.startswith("《") and project_title.endswith("》")):
        project_title = f"《{project_title}》"
    _load_fonts()

    overlay = BytesIO()
    canvas = Canvas(overlay, pagesize=A4, pageCompression=1)

    # Top title block
    _text(canvas, "影谱剧本评估", 68, 722, 21, BOLD, HEADING)
    _text(canvas, "电影剧本", 65, 644, 62, SERIF, HEADING)
    _text(canvas, "评估报告", 65, 572, 62, SERIF, HEADING)

    # Clean project title band (y=546 down to y=426)
    _text(canvas, "评估项目", 68, 514, 10.8, BOLD, BLUE)
    _fit_paragraph(
        canvas, project_title, 68, 496, 458, 58,
        (30, 27, 24, 21, 18, 16, 14, 12), BOLD, INK, "项目名",
        first_line_indent=-9, leading_ratio=1.18,
    )

    # Single Total Score (left of x=291 vertical rule) + Grade Badge & Tagline (right)
    _text(canvas, "总分", 68, 398, 12.2, BOLD, BLUE)
    if total is None:
        _text(canvas, "待定", 68, 338, 42, BOLD, MUTED)
    else:
        _text(canvas, total, 68, 336, 62, "Helvetica-Bold", INK)
        value_width = pdfmetrics.stringWidth(str(total), "Helvetica-Bold", 62)
        _text(canvas, "/ 100", 68 + value_width + 10, 338, 18, "Helvetica", MUTED)

    _text(canvas, "综合评级", 314, 398, 12.2, BOLD, BLUE)
    pill_color = GRADE_COLORS.get(grade_code, BLUE)
    pill_w = max(58, pdfmetrics.stringWidth(grade_code, BOLD, 13.2) + 24)
    canvas.setFillColor(HexColor(pill_color))
    canvas.roundRect(314, 360, pill_w, 25, 6, fill=1, stroke=0)
    canvas.setFont(BOLD, 13.2)
    canvas.setFillColor(HexColor("#FFFFFF"))
    canvas.drawCentredString(314 + pill_w / 2, 368.0, grade_code)

    if grade_tagline.strip():
        _fit_paragraph(
            canvas, " ".join(grade_tagline.split()), 314, 351, 213, 34,
            (11.4, 10.6, 9.8, 9.2), BOLD, INK, "综合评级定性", leading_ratio=1.28,
        )

    # Overall evaluation band (y=311 down to y=233, safely above blue wave at y=231)
    if overall_eval.strip():
        _text(canvas, "整体评价", 68, 296, 10.8, BOLD, BLUE)
        _fit_paragraph(
            canvas, " ".join(overall_eval.split()), 68, 285, 459, 53,
            (10.5, 10.1, 9.7, 9.3, 8.9), REGULAR, INK, "整体评价",
            leading_ratio=1.38, allow_bold=True,
        )

    # Footer over bottom blue wave
    _text(canvas, "本报告由 AI 辅助生成，供剧本评估与改稿参考。", 68, 90, 14, BOLD, FOOTER)
    _text(canvas, "重要创作判断请结合原稿并由人工复核。", 68, 64, 11.5, REGULAR, FOOTER)

    canvas.showPage()
    canvas.save()
    overlay.seek(0)

    writer = PdfWriter()
    page = writer.add_page(PdfReader(ASSETS / "cover-background.pdf").pages[0])
    _clear_retired_badge(page)
    page.merge_page(PdfReader(overlay).pages[0])
    writer.add_metadata({
        "/Title": f"{project_title}电影剧本评估报告",
        "/Author": "影谱",
        "/Subject": "影谱剧本评估",
    })
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("wb") as stream:
        writer.write(stream)
    return output
