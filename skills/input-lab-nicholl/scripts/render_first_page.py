"""Render selectable PDF pages using the approved report layout."""

from argparse import ArgumentParser
from pathlib import Path
import math
import re
from xml.sax.saxutils import escape

from PIL import Image, ImageDraw, ImageFilter
from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import Paragraph
from pypdf import PdfReader

parser = ArgumentParser(description=__doc__)
parser.add_argument("source", type=Path, help="Canonical Markdown report")
parser.add_argument("academy_logo", type=Path)
parser.add_argument("yingpu_logo", type=Path)
parser.add_argument("output", type=Path)
args = parser.parse_args()
source, academy_logo, yingpu_logo, output = args.source, args.academy_logo, args.yingpu_logo, args.output
report = source.read_text(encoding="utf-8-sig")
title = re.search(r"^# 《(.+?)》剧本评估报告", report, re.M).group(1)
info = re.search(r"^## 一、稿件信息[^\n]*\n(.*?)(?=^## )", report, re.M | re.S).group(1)
fields = dict(re.findall(r"^(?:[-*]\s+)?\*\*([^*\n]+)\*\*[：:\s]*([^\n]+)", info, re.M))
positioning = fields.get("定位与类型") or fields.get("定位")
if not positioning:
    manuscript_label = fields.get("稿件", "")
    printed_genre = re.search(r"封面标注([^，。]+)", manuscript_label)
    if not printed_genre:
        raise ValueError("稿件信息未注明定位或类型")
    positioning = printed_genre.group(0)
logline = next(
    (value for label, value in fields.items() if label.startswith("一句话故事核") or label == "Logline"),
    "",
)
if not logline:
    raise ValueError("稿件信息缺少一句话故事核")

total, grade = re.search(
    r"^\*\*(?:总分\s*)?(\d+)\s*/\s*100\s*[｜|]\s*(?:评级\s*[：:]\s*)?([SABCD])(?:\s*档|\b)", report, re.M
).groups()
scoring = re.search(r"^## 二、[^\n]*评分[^\n]*\n(.*?)(?=^## )", report, re.M | re.S).group(1)
md_table = re.search(r"^\|\s*维度\s*\|[^\n]*\n(?:^\|[^\n]+\n?)+", scoring, re.M).group(0)
parsed_table = [
    [cell.strip().replace("**", "").replace(r"\|", "|") for cell in re.split(r"(?<!\\)\|", line.strip().strip("|"))]
    for line in md_table.splitlines()
]
table_headers, _, *score_items = parsed_table
rows = [(int(values[2]), int(values[1])) for values in score_items]
assert len(table_headers) == 5 and all(len(values) == 5 for values in score_items)
assert [weight for _, weight in rows] == [30, 25, 20, 15, 10]
assert sum(score for score, _ in rows) == int(total)
assert all(0 <= score <= weight for score, weight in rows)
for (score, weight), items in zip(rows, score_items, strict=True):
    assert abs(float(items[3].rstrip("%")) - 100 * score / weight) <= 0.51

fonts = Path(__file__).resolve().parent.parent / "assets" / "fonts"
pdfmetrics.registerFont(TTFont("Noto-Regular", str(fonts / "NotoSansSC-400.ttf")))
pdfmetrics.registerFont(TTFont("Noto-Medium", str(fonts / "NotoSansSC-500.ttf")))

W, H = A4
L = 48
R = W - L
PAPER = "#0F0C0A"
PAPER_RGB = (15, 12, 10)
WHITE = "#F5F0E8"
GOLD = "#EDC17F"
AMBER = "#D89855"
MUTED = "#C5B8A9"
SOFT = "#AC9B89"
RULE = "#503726"
GRID = "#634C38"
AXIS = "#6D513B"

cv = Canvas(str(output), pagesize=A4, pageCompression=1, pdfVersion=(1, 4))
cv.setTitle(f"《{title}》剧本评估报告 · 整稿总评")
cv.setSubject("影谱独立评估 · 参照尼科尔评分标准 · 学院标志 ©A.M.P.A.S.®")

def rect(x, y, width, height, shade):
    cv.setFillColor(HexColor(shade))
    cv.rect(x, H - y - height, width, height, stroke=0, fill=1)

def text(x, y, value, size, shade=WHITE, face="Noto-Regular", align="left", tracking=0):
    width = pdfmetrics.stringWidth(value, face, size)
    if tracking:
        width += max(0, len(value) - 1) * tracking
    if align == "right":
        x -= width
    elif align == "center":
        x -= width / 2
    assert x >= 0 and x + width <= W
    t = cv.beginText(x, H - y)
    t.setFont(face, size)
    t.setCharSpace(tracking)
    t.setFillColor(HexColor(shade))
    t.textOut(value)
    cv.drawText(t)

def line(x1, y1, x2, y2, shade, width=0.45):
    cv.setStrokeColor(HexColor(shade))
    cv.setLineWidth(width)
    cv.line(x1, H - y1, x2, H - y2)

def shape(vertices):
    path = cv.beginPath()
    path.moveTo(vertices[0][0], H - vertices[0][1])
    for x, y in vertices[1:]:
        path.lineTo(x, H - y)
    path.close()
    return path

def outline(vertices, shade, width):
    cv.setStrokeColor(HexColor(shade))
    cv.setLineWidth(width)
    cv.drawPath(shape(vertices), stroke=1, fill=0)

def dot(x, y, radius, shade):
    cv.setFillColor(HexColor(shade))
    cv.circle(x, H-y, radius, stroke=0, fill=1)

def brand_image(file, x, y, height):
    with Image.open(file) as im:
        rgba = im.convert("RGBA")
        rgba.thumbnail((640, 640), Image.Resampling.LANCZOS)
        drawn_width = height * rgba.width / rgba.height
        if x is None:
            x = R - drawn_width
        cv.drawImage(ImageReader(rgba), x, H-y-height, drawn_width, height, mask="auto")

def radar_vertices(cx, cy, radius, ratios):
    return [
        (cx + radius * ratio * math.sin(index * math.tau / 5),
         cy - radius * ratio * math.cos(index * math.tau / 5))
        for index, ratio in enumerate(ratios)
    ]

def soft_light(points, top):
    # Generate a local bloom around the score polygon, then overlay precise vector lines.
    x0, y0, width, height = 116, top, 363, 214
    scale = 3
    size = (width * scale, height * scale)
    coords = [(round((x-x0)*scale), round((y-y0)*scale)) for x,y in points]
    field = Image.new("RGB", size, PAPER_RGB)
    wide = Image.new("L", size)
    ImageDraw.Draw(wide).ellipse((80*scale, 29*scale, 284*scale, 205*scale), fill=34)
    wide = wide.filter(ImageFilter.GaussianBlur(41*scale))
    field.paste((115, 56, 24), (0, 0), wide)
    for stroke, color, spread in (
        (170, (233, 153, 73), 8.0),
        (205, (229, 143, 62), 3.1),
    ):
        mask = Image.new("L", size)
        painter = ImageDraw.Draw(mask)
        painter.line(coords + [coords[0]], fill=stroke, width=round(2.8*scale), joint="curve")
        for x,y in coords:
            radius = 3.8*scale
            painter.ellipse((x-radius, y-radius, x+radius, y+radius), fill=stroke)
        mask = mask.filter(ImageFilter.GaussianBlur(spread*scale))
        field.paste(color, (0,0), mask)
    cv.drawImage(ImageReader(field), x0, H-y0-height, width, height)

def para(value, width, size, leading, shade=MUTED, face="Noto-Regular"):
    style = ParagraphStyle(
        "Text", fontName=face, fontSize=size, leading=leading,
        textColor=HexColor(shade), wordWrap="CJK",
    )
    item = Paragraph(escape(value), style)
    _, height = item.wrap(width, H)
    return item, height

def choose_layout():
    type_x = 259
    table_widths = [109, 44, 44, 53, R-L-250]
    profiles = (
        (10.4, 15.4, 10.6, 16.5, 9.55, 13.8, 30, 133, 101, 76),
        (10.0, 14.4, 10.1, 14.7, 9.2, 12.3, 27, 125, 95, 72),
        (9.4, 13.1, 9.6, 13.4, 8.8, 11.4, 25, 117, 89, 66),
    )
    for profile in profiles:
        type_size, type_leading, log_size, log_leading, call_size, call_leading, row_min, chart_offset, table_offset, radius = profile
        type_item, type_height = para(positioning, R-type_x, type_size, type_leading, WHITE)
        type_end = 152 + type_height
        logline_label = max(type_end + 22, 202)
        log_item, log_height = para(logline, R-L, log_size, log_leading, WHITE)
        divider = max(logline_label + 11 + log_height + 17, 278)
        chart_y = divider + 32 + chart_offset
        table_top = chart_y + table_offset
        calls = [para(item[4], table_widths[-1]-18, call_size, call_leading, WHITE) for item in score_items]
        if table_top + 24 + sum(max(row_min, h+11) for _, h in calls) < 782:
            return type_item, type_end, log_item, log_height, logline_label, divider, chart_y, radius, table_top, table_widths, calls, row_min
    raise ValueError("稿件定位、故事核或评分表判词过长，无法完整装入批准的单页首页版式")


(
    type_item, type_end, log_item, log_height, logline_label, divider, cy, radius,
    table_top, widths, calls, row_min,
) = choose_layout()

rect(0, 0, W, H, PAPER)
brand_image(academy_logo, L, 36, 26)
text(L + 37, 46, "NICHOLL FELLOWSHIPS RUBRIC", 8.0, GOLD, "Noto-Medium", tracking=1.02)
text(L + 37, 61, "奥斯卡尼科尔剧本评估报告", 10.0, WHITE, "Noto-Medium")
brand_image(yingpu_logo, None, 35, 26.5)
line(L, 80, R, 80, RULE)

text(L, 120, "稿件信息", 25, WHITE, "Noto-Medium")
type_x = 259
text(L, 144, "名称", 9.9, SOFT, "Noto-Medium")
text(type_x, 144, "定位", 9.9, SOFT, "Noto-Medium")
name = f"《{title}》"
unscaled = pdfmetrics.stringWidth(name, "Noto-Medium", 19)
name_size = min(19, (type_x - L - 17) * 19 / unscaled)
text(L - 3, 171, name, name_size, WHITE, "Noto-Medium")
type_item.drawOn(cv, type_x, H-type_end)
line(235, 136, 235, max(179, type_end), RULE, 0.35)

text(L, logline_label, "Logline", 13.5, GOLD, "Noto-Medium")
log_item.drawOn(cv, L, H-logline_label-11-log_height)
line(L, divider, R, divider, RULE)

section_y = divider + 32
text(L, section_y, "五维评分", 25, WHITE, "Noto-Medium")
summary_value = f"{total} / 100"
score_right = R - 45
score_left = score_right - pdfmetrics.stringWidth(summary_value, "Noto-Medium", 15.4)
text(score_left - 11, section_y-1, "总分", 10.0, MUTED, "Noto-Medium", align="right")
text(score_right, section_y, summary_value, 15.4, GOLD, "Noto-Medium", align="right")
line(R-36, section_y-14, R-36, section_y+2, RULE)
text(R, section_y, f"{grade} 档", 11.0, WHITE, "Noto-Medium", align="right")

cx = W/2
axes = radar_vertices(cx, cy, radius, [1] * 5)
values = radar_vertices(cx, cy, radius, [score/weight for score,weight in rows])
soft_light(values, section_y+15)
cv.saveState()
cv.clipPath(shape(values), fill=0, stroke=0)
cv.linearGradient(cx-38, H-(cy-62), cx+42, H-(cy+65),
    [HexColor("#292016"), HexColor("#593820"), HexColor("#97613A")],
    [0, 0.57, 1], extend=True)
cv.restoreState()
for ratio in (0.25, 0.50, 0.75, 1.0):
    ring = radar_vertices(cx, cy, radius, [ratio] * 5)
    outline(ring, "#624834" if ratio < 1 else "#9D744E", 0.50 if ratio < 1 else 0.8)
for x, y in axes:
    line(cx, cy, x, y, AXIS, 0.42)
    dot(x, y, 1.25, "#BC966E")
outline(values, GOLD, 1.34)
for x, y in values:
    dot(x, y, 2.6, "#F9D49A")
    dot(x, y, 1.15, "#FFF1D3")

positions = (
    (cx, cy-radius-26, "center"),
    (axes[1][0] + 15, axes[1][1] - 5, "left"),
    (axes[2][0] + 16, axes[2][1] - 3, "left"),
    (axes[3][0] - 16, axes[3][1] - 3, "right"),
    (axes[4][0] - 15, axes[4][1] - 5, "right"),
)
for (x, label_y, align), items, (score, weight) in zip(positions, score_items, rows, strict=True):
    text(x, label_y, items[0], 10.2, WHITE, "Noto-Medium", align)
    text(x, label_y+17, f"{score}/{weight}", 13.5, GOLD, "Noto-Medium", align)
text(R, section_y+34, "按得分率绘制，外圈为满分", 8.9, SOFT, align="right")

header_h = 24
rect(L, table_top, R-L, header_h, "#261A13")
x = L
for index, (label, width) in enumerate(zip(table_headers, widths, strict=True)):
    is_numeric = index in (1, 2, 3)
    text(x + (width/2 if is_numeric else 9), table_top+16, label, 9.6,
         GOLD, "Noto-Medium", "center" if is_numeric else "left")
    x += width
top = table_top + header_h
for index, items in enumerate(score_items):
    call, call_height = calls[index]
    height = max(row_min, call_height + 11)
    rect(L, top, R-L, height, "#17110E" if index % 2 == 0 else "#120E0C")
    line(L, top, R, top, RULE, 0.35)
    baseline = top + height/2 + 3.2
    text(L+9, baseline, items[0], 9.5, WHITE, "Noto-Medium")
    x = L + widths[0]
    for column, width in zip(range(1, 4), widths[1:4], strict=True):
        text(x+width/2, baseline, items[column], 9.6,
             GOLD if column == 2 else MUTED, "Noto-Medium" if column == 2 else "Noto-Regular", "center")
        x += width
    call.drawOn(cv, x+9, H-top-(height+call_height)/2)
    top += height
line(L, top, R, top, RULE, 0.5)

assert top < 782, f"Table ends at {top:.1f} pt, outside the page's content area"
line(L, 790, R, 790, RULE)
text(R, 812, "01", 10.0, GOLD, "Noto-Medium", align="right")
cv.showPage()
cv.save()

reader = PdfReader(output)
assert len(reader.pages) == 1
page = reader.pages[0]
assert abs(float(page.mediabox.width) - W) < 0.01
assert abs(float(page.mediabox.height) - H) < 0.01
assert len(list(page.images)) == 3
body = re.sub(r"\s+", "", page.extract_text())
expected = [title, positioning, logline, f"{total}/100", f"{grade}档", *table_headers]
for values, (score, weight) in zip(score_items, rows, strict=True):
    expected.extend([values[0], values[3], values[4], f"{score}/{weight}"])
assert all(re.sub(r"\s+", "", piece) in body for piece in expected), (
    "Missing original Markdown text",
    [piece for piece in expected if re.sub(r"\s+", "", piece) not in body],
)
print(f"{title} {total}/100 {grade} · 5 Markdown rows · table ends at {top:.1f} pt")
