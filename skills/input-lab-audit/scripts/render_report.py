#!/usr/bin/env python3
"""Validate a completed review, calculate scores, and render the fixed PDF."""

import argparse
import json
import os
import re
from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal, ROUND_HALF_UP, localcontext
from functools import partial
from math import prod
from pathlib import Path
from tempfile import TemporaryDirectory
from unicodedata import normalize
from urllib.parse import urlsplit
from xml.sax.saxutils import escape, quoteattr

from reportlab import rl_config
from reportlab.lib.colors import HexColor
from reportlab.lib.enums import TA_CENTER, TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfbase.ttfonts import TTFont, TTFError
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import (
    BaseDocTemplate,
    Frame,
    HRFlowable,
    KeepTogether,
    NextPageTemplate,
    PageBreak,
    PageTemplate,
    Paragraph,
    Spacer,
    Table,
    TableStyle,
)
from reportlab.platypus.doctemplate import LayoutError


DIMENSIONS = {
    "A": ("国家安全与公共秩序", 17),
    "B": ("民族宗教与文化习俗", 12),
    "C": ("历史史实与公职形象", 13),
    "D": ("社会公德与叙事导向", 10),
    "E": ("暴力犯罪与惊悚尺度", 16),
    "F": ("性内容与低俗表达", 10),
    "G": ("未成年人保护", 14),
    "H": ("人格权益与作品权利", 8),
}
SEVERITIES = ("", "轻微", "一般", "显著", "严重", "重大")
RISK_VALUES = tuple(map(Decimal, ("0", "1.5", "3.0", "5.5", "7.5", "9.0")))
SCORE_ANCHORS = tuple(map(Decimal, ("0", "0", "1.5", "3.0", "6.0", "8.5")))
RISK_KINDS = {"rule": "条款触及", "presentation": "呈现尺度", "rights": "权益风险"}
STAGES = {"filing": "备案或剧本报审", "production": "拍摄与后期", "release": "成片审查"}
FOLLOWUPS = {
    "filing": "备案或报审核验",
    "rights": "授权与权益核验",
    "facts": "史实或事实核验",
    "adaptation": "成片确认",
    "publicity": "舆情观察",
}
COVERAGE = {"full": "全稿审读", "partial": "范围受限", "unreadable": "正文未读"}
NO_RISKS = (
    "经对当前版本剧本进行全文审读，并从国家安全与公共秩序、民族宗教、历史与公职形象、"
    "叙事导向、暴力与惊悚、性内容、未成年人保护和相关权益等方面分析，未发现内容合规风险点。"
)

WIDTH, HEIGHT = A4
MARGIN = 54
CONTENT = WIDTH - 2 * MARGIN
INK = HexColor("#2B2529")
MUTED = HexColor("#62585D")
TEAL = HexColor("#17665B")
DARK = HexColor("#2B2529")
LINE = HexColor("#EAE0E2")
WHITE = HexColor("#FFFFFF")
AMBER = HexColor("#925611")
RED = HexColor("#9E392F")
FONT = "ReviewText"
BOLD = "ReviewHeading"
TITLE_FONT = "ReviewTitle"
ASSETS = Path(__file__).resolve().parent.parent / "assets"
COVER_LOGO_PATH = ASSETS / "cover-logo.png"
COVER_TEMPLATE_PATH = ASSETS / "cover-background.pdf"
COVER_ACCENT = HexColor("#B72E35")
COVER_DIVIDER = HexColor("#E6DDDB")
CORAL = HexColor("#DB5058")
ROSE_LIGHT = HexColor("#FDF1F1")
ROSE_TRACK = HexColor("#F5DCDE")
ROSE_ROW = HexColor("#FFF8F7")
BRAND_NAME = "电影剧本内容合规审核Agent"
AI_REVIEW_NOTE = (
    "本报告由 AI 辅助生成，供剧本预审与改稿参考。"
    "涉及正式备案、送审或重要内容判断时，请结合原稿和适用规定进行人工复核。"
)
CITATION_HINT = '<font color="#222222" size="8"> （可点击查看）</font>'
BODY_FONT_FILE = "AlibabaPuHuiTi-3-85-Bold.ttf"
TITLE_FONT_FILE = "DingTalk JinBuTi.ttf"
BUNDLED_FONT = ASSETS / "fonts" / "YingpuSans-Bold.ttf"
SCALE_COLORS = tuple(map(HexColor, ("#82B657", "#ECC25D", "#DB5058")))
DIMENSION_ICONS = {
    # Shield, book, column, heart, warning, speech, child, and document.
    "A": (
        ((12, 22), (21, 18), (20, 10), (17, 5), (12, 2), (7, 5), (4, 10), (3, 18), (12, 22)),
        ((8, 12), (11, 9), (16, 15)),
    ),
    "B": (
        ((12, 5), (8, 8), (3, 8), (3, 20), (8, 20), (12, 17), (16, 20), (21, 20), (21, 8), (16, 8), (12, 5), (12, 17)),
        ((6, 15), (8, 15)), ((16, 15), (18, 15)),
    ),
    "C": (
        ((2, 17), (12, 22), (22, 17), (2, 17)),
        ((6, 14), (6, 6)), ((12, 14), (12, 6)), ((18, 14), (18, 6)), ((3, 3), (21, 3)),
    ),
    "D": (
        ((12, 4), (4, 11), (2, 15), (3, 19), (6, 21), (9, 21), (12, 18),
         (15, 21), (18, 21), (21, 19), (22, 15), (20, 11), (12, 4)),
        ((6, 13), (9, 13), (11, 16), (13, 10), (15, 13), (18, 13)),
    ),
    "E": (
        ((12, 22), (22, 4), (2, 4), (12, 22)),
        ((12, 15), (12, 10)), ((12, 7), (12, 7.5)),
    ),
    "F": (
        ((3, 20), (21, 20), (21, 8), (11, 8), (6, 3), (6, 8), (3, 8), (3, 20)),
        ((7, 16), (17, 16)), ((7, 12), (13, 12)),
    ),
    "G": (
        ((12, 22), (15, 21), (16, 18), (15, 15), (12, 14), (9, 15), (8, 18), (9, 21), (12, 22)),
        ((4, 10), (8, 12), (16, 12), (20, 10)), ((12, 12), (12, 6), (8, 2)), ((12, 6), (16, 2)),
    ),
    "H": (
        ((5, 22), (15, 22), (20, 17), (20, 3), (5, 3), (5, 22)),
        ((15, 22), (15, 17), (20, 17)), ((8, 10), (11, 7), (16, 12)),
    ),
}


LOCATION_NUMBER = r"(?:\d+|[〇零一二两三四五六七八九十百千万]+)"
FORBIDDEN_LOCATION = re.compile(
    rf"第\s*{LOCATION_NUMBER}(?:\s*[-–—~至到]\s*{LOCATION_NUMBER})?\s*[行段]"
    r"|L\d+"
    r"|(?:行号?|段号?|段落)\s*[:#]?\s*\d+",
)


LEGACY_SHORT_QUOTE = re.compile(
    r"^(?:原文短引|短引|原文)\s*[。:：]\s*(.+)$|^「(.+)」$|^“(.+)”$", re.DOTALL,
)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def field(record, key, value_type):
    require(isinstance(record, dict), f"{key} 所在记录应为对象")
    value = record.get(key)
    require(type(value) is value_type, f"{key} 的字段类型应为 {value_type.__name__}")
    return value


def string(record, key, limit=None, allow_empty=False):
    value = field(record, key, str).strip()
    require(value or allow_empty, f"{key} 需要填写")
    require(limit is None or len(value) <= limit, f"{key} 最多 {limit} 字")
    return value


def choice(record, key, options):
    value = field(record, key, str)
    require(value in options, f"{key} 需取以下值之一：{', '.join(options)}")
    return value


def iso_date(value):
    require(type(value) is str and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value), "日期须使用 YYYY-MM-DD")
    return date.fromisoformat(value)


def validate_basis(item, sources, required):
    references = field(item, "basis", list)
    require(references or not required, "计分风险至少需要一条依据")
    for ref in references:
        require(field(ref, "source", str) in sources, "basis.source 需对应已登记的 sources.id")
        string(ref, "article")


def validate_location(record, *, allow_empty=False):
    location = normalize("NFKC", string(record, "location", allow_empty=allow_empty))
    require(
        not FORBIDDEN_LOCATION.search(location),
        "location 不得包含行号或段号，请填写原场号、场次范围或原章节、小节名称",
    )


def validate_evidence(evidence):
    validate_location(evidence)
    string(evidence, "excerpt")
    if "quote" not in evidence:
        return
    quote = field(evidence, "quote", dict)
    string(quote, "text", 100)
    if "location" in quote:
        validate_location(quote, allow_empty=True)
    if "speaker" in quote:
        string(quote, "speaker", allow_empty=True)
    for side in ("before", "after"):
        if side in quote:
            marker = string(quote, side, allow_empty=True)
            require(
                marker in ("", "…", "……"),
                f"quote.{side} 只用于标明省略，可填「…」或「……」",
            )


def validate(data):
    string(data, "title", 80)
    string(data, "version", 100)
    report_date = iso_date(field(data, "report_date", str))
    require("source_check_date" in data, "请提供 source_check_date，无法核验时填 null")
    if data["source_check_date"] is not None:
        require(iso_date(data["source_check_date"]) <= report_date, "依据核验日期不能晚于审核日期")
    coverage = choice(data, "coverage", COVERAGE)
    string(data, "scope")
    risks = field(data, "risks", list)
    require(coverage != "unreadable" or not risks, "正文未读时无法登记剧本风险")
    string(data, "summary", 180, allow_empty=coverage == "full" and not risks)
    if "dimension_summaries" in data:
        summaries = field(data, "dimension_summaries", dict)
        for code in summaries:
            require(code in DIMENSIONS, "dimension_summaries 的键须为 A–H 的一个指标代码")
            string(summaries, code, 60)
    sources = {}
    for source in field(data, "sources", list):
        source_id = field(source, "id", str)
        require(re.fullmatch(r"[A-Z][A-Z0-9-]{0,11}", source_id), "sources.id 应使用简短的大写字母或数字编码")
        require(source_id not in sources, f"来源编号重复：{source_id}")
        string(source, "title")
        url = urlsplit(string(source, "url"))
        require(url.scheme == "https" and url.hostname and not url.username, "依据链接须为公开 HTTPS 地址")
        sources[source_id] = source
    require(data["source_check_date"] is None or sources, "填写了核验日期时须提供公开依据")

    for index, risk in enumerate(risks, 1):
        try:
            choice(risk, "dimension", DIMENSIONS)
            choice(risk, "kind", RISK_KINDS)
            severity = field(risk, "severity", int)
            require(1 <= severity <= 5, "severity 应为 1 至 5 的整数")
            string(risk, "title", 80)
            evidence = field(risk, "evidence", list)
            require(evidence, "至少需要一条可定位证据")
            for example in evidence:
                validate_evidence(example)
            string(risk, "analysis")
            validate_basis(risk, sources, required=True)
            stages = field(risk, "stages", list)
            require(stages and all(type(stage) is str and stage in STAGES for stage in stages), "请填写适用阶段")
            require(len(stages) == len(set(stages)), "适用阶段重复")
            string(risk, "action")
        except ValueError as error:
            raise ValueError(f"风险项 {index} · {error}") from error

    for index, followup in enumerate(field(data, "followups", list), 1):
        try:
            choice(followup, "kind", FOLLOWUPS)
            string(followup, "title")
            validate_location(followup)
            string(followup, "action")
            validate_basis(followup, sources, required=False)
        except ValueError as error:
            raise ValueError(f"核验或观察项 {index} · {error}") from error


def round_score(score):
    return score.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)


def score_risks(risks):
    grouped = defaultdict(list)
    for risk in risks:
        grouped[risk["dimension"]].append(risk["severity"])
    with localcontext() as context:
        context.prec = 40
        scores = {
            code: 10 * (1 - prod((1 - RISK_VALUES[level] / 10 for level in grouped[code]), start=Decimal(1)))
            for code in DIMENSIONS
        }
        base = sum(scores[code] * weight / 100 for code, (_, weight) in DIMENSIONS.items())
        highest = max((risk["severity"] for risk in risks), default=0)
        anchor = SCORE_ANCHORS[highest]
        total = anchor + (10 - anchor) * base / 10
        return round_score(total), {code: round_score(value) for code, value in scores.items()}


def classify(total):
    if total is None:
        return "范围受限", MUTED
    if total == 0:
        return "未发现风险点", TEAL
    if total < 3:
        return "低风险", TEAL
    if total < 6:
        return "中度风险", AMBER
    if total < Decimal("8.5"):
        return "高度风险", RED
    return "极高风险", RED


def named_font(filename):
    windows_fonts = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
    user_windows_fonts = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
    locations = (
        ASSETS / "fonts",
        Path.home() / ".codex" / "fonts",
        windows_fonts,
        user_windows_fonts / "Microsoft" / "Windows" / "Fonts",
    )
    return next((folder / filename for folder in locations if (folder / filename).is_file()), None)


def register_fonts(font_path=None, bold_path=None):
    windows_fonts = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
    stheiti_light = Path("/System/Library/Fonts/STHeiti Light.ttc")
    if font_path:
        pdfmetrics.registerFont(TTFont(FONT, str(font_path)))
    else:
        for path, index in (
            (named_font(BODY_FONT_FILE), 0),
            (BUNDLED_FONT, 0),
            (stheiti_light, 1),
            ("/Library/Fonts/Arial Unicode.ttf", 0),
            ("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc", 0),
            (windows_fonts / "msyh.ttc", 0),
        ):
            if path is not None and Path(path).is_file():
                try:
                    pdfmetrics.registerFont(TTFont(FONT, str(path), subfontIndex=index))
                    break
                except (TTFError, OSError):
                    continue
        else:
            pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    regular = FONT if FONT in pdfmetrics.getRegisteredFontNames() else "STSong-Light"
    heading = regular
    if bold_path:
        pdfmetrics.registerFont(TTFont(BOLD, str(bold_path)))
        heading = BOLD
    elif not font_path and regular == FONT and path == stheiti_light:
        system_bold = Path("/System/Library/Fonts/STHeiti Medium.ttc")
        if system_bold.is_file():
            pdfmetrics.registerFont(TTFont(BOLD, str(system_bold), subfontIndex=1))
            heading = BOLD
    return regular, heading


def register_title_font(font_path=None):
    font_path = font_path or named_font(TITLE_FONT_FILE)
    if font_path is None:
        return None
    pdfmetrics.registerFont(TTFont(TITLE_FONT, str(font_path)))
    return TITLE_FONT


def plain(text):
    return escape(text.strip()).replace("\n", "<br/>")


def check_glyphs(value, font_name):
    font = pdfmetrics.getFont(font_name)
    codepoints = {ord(character) for character in value if not character.isspace()}
    if isinstance(font, TTFont):
        missing = {codepoint for codepoint in codepoints if not font.face.charToGlyph.get(codepoint)}
    else:
        # The CID fallback uses a UCS-2 CMap. BMP glyphs depend on the PDF viewer.
        missing = {codepoint for codepoint in codepoints if codepoint > 0xFFFF or 0xD800 <= codepoint <= 0xDFFF}
    if missing:
        examples = " ".join(f"U+{codepoint:04X}" for codepoint in sorted(missing)[:5])
        raise ValueError(f"字体 {font_name} 缺字（{examples}），请通过 --font、--bold-font 或 --title-font 选择覆盖这些字形的字体")


def checked_paragraph(value, style):
    paragraph = Paragraph(value, style)
    for fragment in paragraph.frags:
        check_glyphs(fragment.text, fragment.fontName)
    return paragraph


def draw_cover_background(canvas):
    canvas.setFillColor(COVER_ACCENT)
    canvas.rect(MARGIN, 713, 3.2, 43, stroke=0, fill=1)

    center = WIDTH / 2
    colors = [
        HexColor("#D91F2D"), HexColor("#ED3039"), HexColor("#F87070"),
        HexColor("#FBC4BC"), WHITE,
    ]
    positions = [0, 0.27, 0.60, 0.84, 1]
    distances = (244, 230, 217, 204, 191, 178, 165, 152, 139, 126, 113, 100, 88, 76)
    for direction in (-1, 1):
        for index, distance in enumerate(distances):
            inner = center - direction * 1.15
            outer = center + direction * distance
            edge_offset = 7 * (1 - index / (len(distances) - 1)) + (index % 3) * 2.2
            path = canvas.beginPath()
            path.moveTo(inner, 609)
            path.lineTo(outer, 654 + edge_offset)
            path.lineTo(outer, 324 - edge_offset)
            path.lineTo(inner, 376)
            path.close()
            canvas.saveState()
            canvas.clipPath(path, stroke=0, fill=0)
            canvas.setFillAlpha(0.26 if index < 6 else 0.21)
            canvas.linearGradient(inner, 0, outer, 0, colors, positions=positions, extend=True)
            canvas.restoreState()


    canvas.setStrokeColor(COVER_DIVIDER)
    canvas.setLineWidth(0.65)
    canvas.line(MARGIN, 131, WIDTH - MARGIN, 131)
    canvas.setStrokeColor(COVER_ACCENT)
    canvas.setLineWidth(0.9)
    canvas.line(MARGIN, 131, MARGIN + 50, 131)


class Report:
    def __init__(self, data, fonts, cover_font=None):
        self.data = data
        self.font, self.bold = fonts
        self.title_font = cover_font or self.bold
        self.logo = ImageReader(str(COVER_LOGO_PATH))
        self.is_full = data["coverage"] == "full"
        self.risks = sorted(data["risks"], key=lambda risk: (-risk["severity"], risk["dimension"]))
        self.sources = {source["id"]: source for source in data["sources"]}
        self.counts = Counter(risk["dimension"] for risk in self.risks)
        total, self.scores = score_risks(self.risks)
        self.total = total if self.is_full else None
        self.label, self.accent = classify(self.total)
        self.styles = {
            "body": self.style("body", 10.9, 17.6, spaceAfter=7),
            "small": self.style("small", 9.6, 14.3, color=MUTED, spaceAfter=6),
            "title": self.style("title", 27, 34, title=True, color=DARK, spaceAfter=12, keepWithNext=True),
            "item": self.style("item", 15, 21, title=True, color=COVER_ACCENT, spaceAfter=5, keepWithNext=True),
            "tag": self.style("tag", 10, 16, color=COVER_ACCENT, spaceAfter=5, keepWithNext=True),
        }

    def style(self, name, size, leading, bold=False, color=INK, title=False, **settings):
        font = self.title_font if title else (self.bold if bold else self.font)
        return ParagraphStyle(
            name, fontName=font, fontSize=size, leading=leading, textColor=color, wordWrap="CJK", **settings
        )

    def heading_font(self, value):
        if self.title_font != self.bold:
            try:
                check_glyphs(value, self.title_font)
            except ValueError:
                return self.bold
        return self.title_font

    def text(self, canvas, x, y, value, size, color=INK, bold=False, right=False, title=False):
        value = str(value)
        font = self.heading_font(value) if title else (self.bold if bold else self.font)
        check_glyphs(value, font)
        canvas.setFillColor(color)
        canvas.setFont(font, size)
        painter = canvas.drawRightString if right else canvas.drawString
        painter(x, y, value)

    def block(self, canvas, x, top, value, width, size, leading, height, color=INK, bold=False):
        for factor in (1.0, 0.90, 0.80, 0.72):
            paragraph = checked_paragraph(plain(value), self.style("fixed", size * factor, leading * factor, bold, color))
            _, used = paragraph.wrap(width, height)
            if used <= height:
                paragraph.drawOn(canvas, x, top - used)
                return top - used
        raise ValueError("固定页面的文字超出可用版面，请精简片名、稿件标识或总体结论")

    def brand(self, canvas, logo_width):
        self.text(canvas, MARGIN, HEIGHT - 50, BRAND_NAME, 10.8, DARK)
        logo_width_px, logo_height_px = self.logo.getSize()
        logo_height = logo_width * logo_height_px / logo_width_px
        canvas.drawImage(
            str(COVER_LOGO_PATH), WIDTH - MARGIN - logo_width, HEIGHT - 45 - logo_height / 2,
            width=logo_width, height=logo_height, mask="auto",
        )

    def inside_page(self, canvas, _document):
        self.brand(canvas, 62)
        canvas.setStrokeColor(LINE)
        canvas.setLineWidth(0.55)
        canvas.line(MARGIN, HEIGHT - 75, WIDTH - MARGIN, HEIGHT - 75)
        self.footer(canvas)

    def footer(self, canvas):
        canvas.setStrokeColor(LINE)
        canvas.line(MARGIN, 52, WIDTH - MARGIN, 52)
        self.text(canvas, MARGIN, 34, "电影剧本内容合规审核  /  文本预审", 9, MUTED)
        self.text(canvas, WIDTH - MARGIN, 34, f"{canvas.getPageNumber():02d}", 9, MUTED, right=True)

    def cover_background(self, canvas):
        # A ReportLab-only installation can draw the same cover directly.
        try:
            from pdfrw import PdfReader
            from pdfrw.buildxobj import pagexobj
            from pdfrw.toreportlab import makerl
        except ImportError:
            draw_cover_background(canvas)
            return
        if not COVER_TEMPLATE_PATH.is_file():
            draw_cover_background(canvas)
            return
        template = PdfReader(str(COVER_TEMPLATE_PATH)).pages[0]
        canvas.doForm(makerl(canvas, pagexobj(template)))

    def cover_title(self, canvas):
        title = f"《{self.data['title']}》"
        font = self.heading_font(title)
        width, top, height = 236, 587, 52
        for size in (29, 25, 21, 17, 13, 10):
            style = ParagraphStyle(
                "coverTitle", fontName=font, fontSize=size, leading=size * 1.24,
                textColor=WHITE, wordWrap="CJK", alignment=TA_CENTER,
            )
            paragraph = checked_paragraph(plain(title), style)
            _, used = paragraph.wrap(width, height)
            if used <= height:
                paragraph.drawOn(canvas, (WIDTH - width) / 2, top - used)
                return
        raise ValueError("片名在封面无法完整排版，请检查片名中的换行")

    def cover_centered(self, canvas, y, value, size):
        check_glyphs(value, self.font)
        canvas.setFillColor(WHITE)
        canvas.setFont(self.font, size)
        canvas.drawCentredString(WIDTH / 2, y, value)

    def cover(self, canvas, _document):
        self.cover_background(canvas)
        self.brand(canvas, 94)
        self.text(canvas, MARGIN + 16, 745, "中国大陆院线电影 · 剧本文本预审", 10.5, MUTED)
        self.text(canvas, MARGIN + 16, 716, "电影剧本内容合规审核报告", 24.5, DARK, title=True)

        self.cover_title(canvas)
        self.cover_centered(canvas, 522, "综合风险分", 11.5)
        if self.total is None:
            self.cover_centered(canvas, 443, "未评定", 38)
        else:
            score, scale = str(self.total), "/ 10"
            score_size, scale_size, gap = 82, 23, 8
            score_width = pdfmetrics.stringWidth(score, "Helvetica", score_size)
            scale_width = pdfmetrics.stringWidth(scale, self.font, scale_size)
            x = (WIDTH - score_width - gap - scale_width) / 2
            canvas.setFillColor(WHITE)
            canvas.setFont("Helvetica", score_size)
            canvas.drawString(x, 439, score)
            canvas.setFont(self.font, scale_size)
            canvas.drawString(x + score_width + gap, 441, scale)
        self.cover_centered(canvas, 403, f"{self.label} · {len(self.risks)} 项计分风险", 12)

        self.text(canvas, MARGIN, 274, "总体结论", 13.4, COVER_ACCENT, title=True)
        summary = NO_RISKS if self.is_full and not self.risks else self.data["summary"]
        self.block(canvas, MARGIN, 254, summary, CONTENT, 12.8, 21.2, 97)

        for x, label in ((MARGIN, "审核稿件"), (329, "审核日期"), (454, "审读范围")):
            self.text(canvas, x, 108, label, 9.5, MUTED)
        version = " ".join(self.data["version"].split())
        version_bottom = self.block(canvas, MARGIN, 92, version, 265, 11.1, 15, 44)
        self.text(canvas, 329, 80, self.data["report_date"], 11.1)
        self.text(canvas, 454, 80, COVERAGE[self.data["coverage"]], 11.1)

        note_y = min(57, version_bottom - 9)
        self.text(canvas, MARGIN, note_y, "AI 辅助审读说明", 8.8, MUTED)
        note_top = note_y - 9
        self.block(canvas, MARGIN, note_top, AI_REVIEW_NOTE, CONTENT, 8.5, 12, note_top - 12, MUTED)

    def dashboard(self, canvas, document):
        self.inside_page(canvas, document)
        self.text(canvas, MARGIN, 714, "分项评分速览", 31, DARK, title=True)
        note = "八项指标共用 0–10 分刻度，分值越高代表已识别的风险越大。"
        if not self.is_full:
            note = "范围受限时仅展示已见风险的分项分值，其余分项显示「—」。"
        self.text(canvas, MARGIN, 684, note, 11, MUTED)

        bar_x, bar_width = 250, 185
        weight_x, score_x, count_x = 226, 488, WIDTH - MARGIN - 11
        accent_y = 650
        for x, label, right in (
            (MARGIN + 11, "审核指标", False), (weight_x, "权重", True),
            (bar_x, "风险分（0–10）", False), (score_x, "分值", True), (count_x, "风险点", True),
        ):
            self.text(canvas, x, accent_y, label, 10.1, COVER_ACCENT, right=right)
        canvas.setStrokeColor(LINE)
        canvas.setLineWidth(0.55)
        canvas.line(MARGIN, 638, WIDTH - MARGIN, 638)

        for index in range(len(DIMENSIONS)):
            if index % 2 == 0:
                y = 600 - index * 24
                canvas.setFillColor(ROSE_ROW)
                canvas.roundRect(MARGIN, y - 11, CONTENT, 22, 4, stroke=0, fill=1)
        canvas.setStrokeColor(LINE)
        for tick in range(0, 11, 2):
            x = bar_x + bar_width * tick / 10
            canvas.line(x, 420, x, 611)
            self.text(canvas, x + 4, 620, tick, 8.6, MUTED, right=True)

        for index, (code, (label, weight)) in enumerate(DIMENSIONS.items()):
            y = 600 - index * 24
            count = self.counts[code]
            value = self.scores[code]
            show = self.is_full or count
            canvas.setFillColor(ROSE_LIGHT)
            canvas.roundRect(MARGIN + 9, y - 7, 20, 15, 4, stroke=0, fill=1)
            self.text(canvas, MARGIN + 15, y - 3.7, code, 9.1, COVER_ACCENT)
            self.text(canvas, MARGIN + 38, y - 4, label, 11.3)
            self.text(canvas, weight_x, y - 4, f"{weight}%", 10.9, MUTED, right=True)
            score_text = str(value) if show else "—"
            count_text = str(count) if show else "—"
            self.text(canvas, score_x, y - 5, score_text, 13.2, COVER_ACCENT if show and value else DARK, right=True)
            self.text(canvas, count_x, y - 4, count_text, 10.9, MUTED, right=True)
            if show:
                canvas.setFillColor(ROSE_TRACK)
                canvas.roundRect(bar_x, y - 4, bar_width, 8, 4, stroke=0, fill=1)
                if value:
                    fill = bar_width * float(value) / 10
                    canvas.setFillColor(CORAL)
                    canvas.roundRect(bar_x, y - 4, fill, 8, min(4, fill / 2), stroke=0, fill=1)

        self.dimension_cards(canvas)
        self.text(
            canvas, MARGIN, 67,
            "分项按严重度合成，综合分结合权重及最高严重度。核验与观察不计分。",
            8.2, MUTED,
        )

    def dimension_cards(self, canvas):
        self.text(canvas, MARGIN, 380, "维度解读", 17, DARK, title=True)
        grouped = defaultdict(list)
        for risk in self.risks:
            grouped[risk["dimension"]].append(risk)
        width = (CONTENT - 24) / 2
        for index, (code, (label, _)) in enumerate(DIMENSIONS.items()):
            row, column = divmod(index, 2)
            x = MARGIN + column * (width + 24)
            top = 365 - row * 70
            self.dimension_icon(canvas, code, x, top - 25)
            self.text(canvas, x + 28, top - 19, label, 11.7, DARK, title=True)
            risks = grouped[code]
            score = self.scores[code] if self.is_full or risks else None
            self.dimension_scale(canvas, x + width - 65, top - 21, score)
            counts, overview = self.dimension_card_text(code, risks)
            self.block(canvas, x, top - 27, counts, width, 9.4, 11.5, 11.5, COVER_ACCENT if risks else MUTED)
            if overview:
                self.block(canvas, x, top - 41, overview, width, 9, 11.8, 30, MUTED)
            if row < 3:
                canvas.setStrokeColor(LINE)
                canvas.setLineWidth(0.4)
                canvas.line(x, top - 68, x + width, top - 68)

    def dimension_card_text(self, code, risks):
        if not risks:
            if self.is_full:
                return "未发现计分风险", ""
            if self.data["coverage"] == "unreadable":
                return "未评定", "正文待补充。"
            return "未评定", "已读范围内未见计分风险。"

        totals = Counter(risk["severity"] for risk in risks)
        counts = "、".join(f"{totals[level]} 条{SEVERITIES[level]}" for level in sorted(totals, reverse=True))
        overview = self.data.get("dimension_summaries", {}).get(code)
        if overview:
            return counts, " ".join(overview.split())

        titles = "、".join(" ".join(risk["title"].split()) for risk in risks)
        if len(titles) <= 57:
            return counts, f"涉及{titles}。"
        return counts, f"涉及{titles[:46].rstrip('、，。')}…，详见风险详情。"

    def dimension_icon(self, canvas, code, x, y):
        canvas.setFillColor(ROSE_LIGHT)
        canvas.roundRect(x, y, 22, 22, 5, stroke=0, fill=1)
        canvas.saveState()
        canvas.translate(x + 3, y + 3)
        canvas.scale(2 / 3, 2 / 3)
        canvas.setStrokeColor(COVER_ACCENT)
        canvas.setLineWidth(1.65)
        canvas.setLineCap(1)
        canvas.setLineJoin(1)
        for first, *points in DIMENSION_ICONS[code]:
            path = canvas.beginPath()
            path.moveTo(*first)
            for point in points:
                path.lineTo(*point)
            canvas.drawPath(path)
        canvas.restoreState()

    def dimension_scale(self, canvas, x, y, score):
        width, height = 53, 3.5
        self.text(canvas, x - 10.5, y - 0.3, "低", 6.7, MUTED)
        self.text(canvas, x + width + 4, y - 0.3, "高", 6.7, MUTED)
        if score is None:
            canvas.setFillColor(LINE)
            canvas.roundRect(x, y, width, height, height / 2, stroke=0, fill=1)
            return

        canvas.saveState()
        clip = canvas.beginPath()
        clip.roundRect(x, y, width, height, height / 2)
        canvas.clipPath(clip, stroke=0, fill=0)
        canvas.linearGradient(x, y, x + width, y, SCALE_COLORS, positions=(0, 0.5, 1))
        canvas.restoreState()
        canvas.setFillColor(WHITE)
        canvas.setStrokeColor(COVER_ACCENT)
        canvas.setLineWidth(0.9)
        canvas.circle(x + width * float(score) / 10, y + height / 2, 2.65, stroke=1, fill=1)

    def paragraph(self, value, style="body"):
        selected = self.styles[style]
        if selected.fontName != self.title_font or self.title_font == self.bold:
            return checked_paragraph(value, selected)
        try:
            return checked_paragraph(value, selected)
        except ValueError:
            fallback = ParagraphStyle(f"{style}Fallback", parent=selected, fontName=self.bold)
            return checked_paragraph(value, fallback)

    def labeled(self, label, value, style="body"):
        prefix = f'<font name="{self.bold}">{escape(label)}</font>'
        return self.paragraph(f"{prefix}　{value}", style)

    def detail_paragraph(self, value, *, size=10.7, leading=16.8, color=INK, title=False, markup=False, **settings):
        font = self.heading_font(value) if title else self.font
        style = self.style("riskDetail", size, leading, color=color, **settings)
        style.fontName = font
        return checked_paragraph(value if markup else plain(value), style)

    def detail_title(self, label):
        return self.detail_paragraph(label, size=16.2, leading=21.8, color=DARK, title=True, keepWithNext=True)

    def citation_link(self, label, source):
        return f'<link href={quoteattr(source["url"])} color="#B72E35">{plain(label)}{CITATION_HINT}</link>'

    def basis_text(self, references):
        links = [
            self.citation_link(f"{ref['source']} {ref['article']}", self.sources[ref["source"]])
            for ref in references
        ]
        return "　".join(links)

    def risk_kicker(self, index):
        columns = [38, CONTENT - 177, 139]
        cells = [
            self.detail_paragraph(f"R{index:02d}", color=COVER_ACCENT, size=9.5, leading=13),
            self.detail_paragraph("风险点与修改建议", color=MUTED, size=9.8, leading=13),
            self.detail_paragraph(f"《{self.data['title']}》", color=MUTED, size=9.9, leading=13, title=True, alignment=TA_RIGHT),
        ]
        table = Table([cells], colWidths=columns, hAlign="LEFT")
        table.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (0, 0), ROSE_LIGHT),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("LEFTPADDING", (0, 0), (1, 0), 8),
            ("TOPPADDING", (0, 0), (-1, -1), 2.2),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 2.2),
            ("RIGHTPADDING", (2, 0), (2, 0), 0),
        ]))
        return table

    def risk_metadata(self, risk):
        stage = "、".join(STAGES[key] for key in risk["stages"])
        severity = risk["severity"]
        labels = ("主指标", "严重度", "风险类别", "相关阶段")
        values = (
            DIMENSIONS[risk["dimension"]][0],
            f"{severity} 级 · {SEVERITIES[severity]}",
            RISK_KINDS[risk["kind"]],
            stage,
        )
        cells = []
        for index, (label, value) in enumerate(zip(labels, values)):
            cells.append([
                self.detail_paragraph(label, size=8.6, leading=12, color=MUTED),
                Spacer(1, 4),
                self.detail_paragraph(value, size=10.5, leading=14.5, color=COVER_ACCENT if index == 1 else DARK),
            ])
        table = Table([cells], colWidths=[137, 98, 89, CONTENT - 324], hAlign="LEFT", cornerRadii=[6] * 4)
        table.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, -1), ROSE_LIGHT),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (-1, -1), 13),
            ("RIGHTPADDING", (0, 0), (-1, -1), 8),
            ("TOPPADDING", (0, 0), (-1, -1), 9),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 9),
        ]))
        return table

    def detail_box(self, elements, fill, *, accent=False):
        box = Table([[elements]], colWidths=[CONTENT], hAlign="LEFT", splitInRow=1, cornerRadii=[6] * 4)
        paint = [
            ("BACKGROUND", (0, 0), (-1, -1), fill),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (-1, -1), 14),
            ("RIGHTPADDING", (0, 0), (-1, -1), 13),
            ("TOPPADDING", (0, 0), (-1, -1), 9),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 10),
        ]
        if accent:
            paint.append(("LINEBEFORE", (0, 0), (0, 0), 2.0, COVER_ACCENT))
        box.setStyle(TableStyle(paint))
        return box

    def short_quote(self, text, byline=""):
        label = f"原文短引　{byline}" if byline else "原文短引"
        markup = (
            f'<font color="#62585D">{plain(label)}　</font>'
            f'<font color="#B72E35">「{plain(text)}」</font>'
        )
        return self.detail_paragraph(markup, size=10.4, leading=16, markup=True)

    def evidence_box(self, evidence):
        rows = [
            self.detail_paragraph(evidence["location"], size=10.5, leading=14.2, color=COVER_ACCENT),
            Spacer(1, 4),
        ]
        excerpt = evidence["excerpt"].strip()
        quote = evidence.get("quote")
        legacy = LEGACY_SHORT_QUOTE.fullmatch(excerpt) if quote is None else None
        if quote is not None:
            byline = " · ".join(
                value for key in ("location", "speaker")
                if (value := quote.get(key, "").strip())
            )
            original = f"{quote.get('before', '').strip()}{quote['text'].strip()}{quote.get('after', '').strip()}"
            rows.extend([self.short_quote(original, byline), Spacer(1, 2)])
            if not re.match(r"^转述(?:[。:：]|\s)", excerpt):
                excerpt = f"转述。{excerpt}"
        if legacy is None:
            rows.append(self.detail_paragraph(excerpt, size=10.4, leading=16.2))
        else:
            original = next(value for value in legacy.groups() if value is not None)
            for opening, closing in (("「", "」"), ("“", "”")):
                if original.startswith(opening) and original.endswith(closing):
                    original = original[1:-1]
                    break
            rows.append(self.short_quote(original))
        return self.detail_box(rows, ROSE_ROW)

    def risk_card(self, risk, index):
        result = [
            KeepTogether([self.risk_kicker(index), Spacer(1, 9),
                          self.detail_paragraph(risk["title"], title=True, size=26, leading=32, color=DARK),
                          Spacer(1, 10), self.risk_metadata(risk)]),
            Spacer(1, 14),
            self.detail_title("剧本证据"),
            Spacer(1, 4),
        ]
        for evidence in risk["evidence"]:
            result.extend([self.evidence_box(evidence), Spacer(1, 6)])

        action = [
            self.detail_paragraph("修改建议", title=True, size=16.2, leading=21.8, color=COVER_ACCENT),
            Spacer(1, 4),
            self.detail_paragraph(risk["action"], size=10.8, leading=17),
        ]
        result.extend([
            Spacer(1, 9),
            self.detail_title("风险判断"),
            Spacer(1, 3),
            self.detail_paragraph(risk["analysis"], size=10.8, leading=17),
            Spacer(1, 9),
            HRFlowable(width="100%", thickness=0.5, color=LINE),
            Spacer(1, 8),
            self.detail_paragraph("对应依据", title=True, size=11.5, leading=15.5, color=COVER_ACCENT, keepWithNext=True),
            Spacer(1, 3),
        ])
        for ref in risk["basis"]:
            source = self.sources[ref["source"]]
            link = self.citation_link(f"{ref['source']}　{source['title']}　{ref['article']}", source)
            result.append(self.detail_paragraph(link, size=9.35, leading=14.5, markup=True))
        result.extend([Spacer(1, 17), self.detail_box(action, ROSE_LIGHT, accent=True)])
        return result

    def body(self):
        story = []
        if self.risks:
            for index, risk in enumerate(self.risks, 1):
                if index > 1:
                    story.append(PageBreak())
                story.extend(self.risk_card(risk, index))
        else:
            no_detail = "本次全稿审读未发现需要列项的内容合规风险。"
            if not self.is_full:
                no_detail = "当前材料范围内无可列示的风险证据，完整稿件待审。"
            story.extend([
                self.paragraph("风险点与修改建议", "title"),
                self.paragraph(no_detail),
            ])

        if self.risks:
            story.append(PageBreak())
        story.append(self.paragraph("核验事项与观察点", "title"))
        if self.data["followups"]:
            for kind, label in FOLLOWUPS.items():
                for item in self.data["followups"]:
                    if item["kind"] != kind:
                        continue
                    story.extend([
                        self.paragraph(label, "tag"),
                        self.paragraph(plain(item["title"]), "item"),
                        self.labeled("定位", plain(item["location"]), "small"),
                        self.labeled("核验或处理", plain(item["action"])),
                    ])
                    if item["basis"]:
                        story.append(self.labeled("对应依据", self.basis_text(item["basis"]), "small"))
                    story.append(Spacer(1, 12))
        else:
            message = "本次审读无单列核验事项或观察点。" if self.is_full else "等待补齐材料后核验。"
            story.append(self.paragraph(message))

        checked = self.data["source_check_date"] or "本次未完成在线核验"
        if self.risks and self.data["followups"]:
            story.append(PageBreak())
        story.extend([
            self.paragraph("审查范围与依据", "title"),
            self.labeled("审读范围", plain(self.data["scope"])),
            self.paragraph("本报告为剧本阶段的内部风险研判，正式审查结论由主管部门依据实际送审材料作出。", "small"),
            self.labeled("公开依据核验", plain(checked), "small"),
        ])
        link_color = "#" + COVER_ACCENT.hexval()[2:]
        for source_id, source in self.sources.items():
            link = f'<link href={quoteattr(source["url"])} color="{link_color}">{plain(source["title"])}</link>'
            story.append(self.labeled(source_id, link, "small"))
        return story

    def render(self, path):
        frame = Frame(MARGIN, 69, CONTENT, HEIGHT - 165, leftPadding=0, rightPadding=0)
        document = BaseDocTemplate(
            str(path), pagesize=A4, title=f"{self.data['title']}｜电影剧本内容合规审核报告",
            subject="中国大陆院线电影剧本阶段内容合规预审",
        )
        document.addPageTemplates([
            PageTemplate("cover", [frame], onPage=self.cover),
            PageTemplate("dashboard", [frame], onPage=self.dashboard),
            PageTemplate("body", [frame], onPage=self.inside_page),
        ])
        document.build([
            NextPageTemplate("dashboard"), PageBreak(),
            NextPageTemplate("body"), PageBreak(),
            *self.body(),
        ], canvasmaker=partial(Canvas, pdfVersion=(1, 4)))
        return document.page


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("review", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--font", type=Path, help="body Chinese TrueType font")
    parser.add_argument("--bold-font", type=Path, help="bold Chinese TrueType font")
    parser.add_argument("--title-font", "--cover-font", type=Path, help="Chinese report title TrueType font")
    parser.add_argument("--manifest", type=Path, help="新的文件交付清单路径")
    args = parser.parse_args()
    # Use binary Flate streams directly instead of adding an ASCII85 pass.
    rl_config.useA85 = 0
    try:
        require(args.output.suffix.lower() == ".pdf", "输出文件名须以 .pdf 结尾")
        manifest_path = args.manifest or args.output.with_suffix(".manifest.json")
        require(manifest_path.suffix.lower() == ".json" and
                manifest_path.resolve() not in (args.review.resolve(), args.output.resolve()),
                "交付清单须为独立的 .json 文件，不能覆盖报告输入")
        require(not args.output.exists() and not manifest_path.exists(), "输出或交付清单已有文件，请选择新路径")
        data = json.loads(args.review.read_text(encoding="utf-8"))
        validate(data)
        fonts = register_fonts(args.font, args.bold_font)
        report = Report(data, fonts, register_title_font(args.title_font))
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix="audit-render-") as working:
            candidate = Path(working) / "report.pdf"
            pages = report.render(candidate)
            with args.output.open("xb") as stream:
                stream.write(candidate.read_bytes())
        files = [{"path": str(args.output.resolve())}]
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        with manifest_path.open("x", encoding="utf-8") as stream:
            json.dump({"version": 1, "files": files}, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
    except (ValueError, OSError, TTFError, LayoutError) as error:
        parser.exit(2, f"{parser.prog}: {error}\n")
    print(json.dumps({
        "status": "succeeded", "path": str(args.output.resolve()), "pages": pages,
        "total_score": f"{round_score(report.total):.1f}" if report.total is not None else None,
        "grade": report.label, "coverage": data["coverage"],
        "manifest_path": str(manifest_path.resolve()), "files": files,
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
