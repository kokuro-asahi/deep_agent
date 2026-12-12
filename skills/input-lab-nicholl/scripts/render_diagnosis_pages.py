"""Render selectable PDF pages using the approved report layout."""

from argparse import ArgumentParser
from pathlib import Path
import re
from xml.sax.saxutils import escape

from PIL import Image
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

def section(index):
    return re.search(rf"^## {index}、[^\n]*\n(.*?)(?=^## |\Z)", report, re.M | re.S).group(1)

def paragraphs(body):
    return [re.sub(r"\s*\n\s*", "", block) for block in re.split(r"\n\s*\n", body.strip()) if block.strip()]

overview = [
    block for block in paragraphs(section("二"))
    if not block.startswith("|") and not re.match(r"^\*\*(?:总分\s*)?\d+\s*/\s*100", block)
]
raw_pillars = re.findall(
    r"^###[ \t]+(?:\d+[.、][ \t]*)?([^\n]+)\n(.*?)(?=^###[ \t]+|\Z)",
    section("三"),
    flags=re.M | re.S,
)
pillars = []
for heading, evaluation in raw_pillars:
    match = re.fullmatch(r"(.*?)\s*[（(]?\s*(\d+)\s*/\s*(\d+)\s*[）)]?\s*", heading.strip())
    name, points, weight = match.groups()
    pillars.append((name.rstrip("（(").strip(), int(points), int(weight), paragraphs(evaluation)))
assert overview and len(pillars) == 5
assert [weight for _, _, weight, _ in pillars] == [30, 25, 20, 15, 10]

shankou_emphasis = (
    (
        "《山口》最能立住的是一扇开了又关、关了又开的旧横栏。",
        "问题是这股压力后来没再持续落在他身上。",
        "读者还缺一拍人物行动。",
        "先让停岗后的小军为了保住交货或父亲的信用亲手推动一件事，再把公交站那一下补实。",
    ),
    (
        "小军的选择有反复，每一次反复都改变下一场他还能做什么。",
        "中段真正松掉的是第 39 至 47 场。",
    ),
    (
        "从想出力到真能和别人一起出力",
        "那一步目前从价钱和说情直接跳到门关上",
    ),
    (
        "车、窗、声音都在先出现时做过别的事，回收才显得自然。",
        "疑问留住了，冲突却在两场中间溜过去。",
    ),
    (
        "最有地方味的是人在熟人面前怎么谈条件。",
        "谁欠谁的、谁怕给谁添麻烦，暂时退到了后面。",
    ),
    (
        "人全回来。坏了两垄",
        "村里有人也要付出一点、调过一个习惯，这个结局会多留一层余味。",
    ),
)
def choose_emphasis():
    groups = [overview, *(pillar[3] for pillar in pillars)]
    result = []
    for index, group in enumerate(groups):
        # Keep the approved highlights wherever the matching source phrase still exists.
        if title == "山口":
            approved = shankou_emphasis[index]
            matches = tuple(anchor for anchor in approved if any(anchor in item for item in group))
            if matches:
                result.append(matches)
                continue
        lead = re.match(r"^.{8,100}?[。！？]", group[0])
        result.append((lead.group(),) if lead and not any("**" in item for item in group) else ())
    return result


emphasis = choose_emphasis()

def inline(text, anchors):
    pattern = r"\*\*(?P<marked>.+?)\*\*"
    if anchors:
        pattern += "|" + "|".join(re.escape(anchor) for anchor in sorted(anchors, key=len, reverse=True))
    spans = []
    end = 0
    for item in re.finditer(pattern, text):
        spans.append(escape(text[end:item.start()]))
        spans.append(f'<font color="#FFF5E6"><b>{escape(item.group("marked") or item.group())}</b></font>')
        end = item.end()
    spans.append(escape(text[end:]))
    return "".join(spans)

fonts = Path(__file__).resolve().parent.parent / "assets" / "fonts"
for name, weight in (("Noto-Regular", 400), ("Noto-Medium", 500), ("Noto-Bold", 700)):
    pdfmetrics.registerFont(TTFont(name, str(fonts / f"NotoSansSC-{weight}.ttf")))
pdfmetrics.registerFontFamily("Noto-Regular", normal="Noto-Regular", bold="Noto-Bold",
                              italic="Noto-Regular", boldItalic="Noto-Bold")

W, H = A4
L = 48
R = W - 48
limit = 774
page_number = 2
PAPER = "#0F0C0A"
WHITE = "#F5F0E8"
GOLD = "#EDC17F"
BODY = "#DBD1C6"
SOFT = "#AC9B89"
RULE = "#503726"
paragraph_style = ParagraphStyle(
    "Diagnosis", fontName="Noto-Regular", fontSize=11.05, leading=20.0,
    textColor=HexColor(BODY), wordWrap="CJK",
)
cv = Canvas(str(output), pagesize=A4, pageCompression=1, pdfVersion=(1, 4))
cv.setTitle(f"《{title}》剧本评估报告 · 综合判断与五维诊断")
cv.setSubject("影谱独立评估 · 学院标志 ©A.M.P.A.S.®")

def label(value, x, y, size, shade=WHITE, face="Noto-Medium", align="left", tracking=0):
    if align == "right":
        x -= pdfmetrics.stringWidth(value, face, size)
    t = cv.beginText(x, H - y)
    t.setFont(face, size)
    t.setCharSpace(tracking)
    t.setFillColor(HexColor(shade))
    t.textOut(value)
    cv.drawText(t)

def line(y, shade=RULE, width=0.45):
    cv.setStrokeColor(HexColor(shade))
    cv.setLineWidth(width)
    cv.line(L, H-y, R, H-y)

def mark(path, x, y, height):
    with Image.open(path) as asset:
        im = asset.convert("RGBA")
        im.thumbnail((640, 640), Image.Resampling.LANCZOS)
        width = height * im.width / im.height
        cv.drawImage(ImageReader(im), R-width if x is None else x, H-y-height, width, height, mask="auto")

def page_header(heading):
    cv.setFillColor(HexColor(PAPER))
    cv.rect(0, 0, W, H, fill=1, stroke=0)
    mark(academy_logo, L, 36, 26)
    label("NICHOLL FELLOWSHIPS RUBRIC", L+37, 46, 8.0, GOLD, tracking=1.02)
    label("奥斯卡尼科尔剧本评估报告", L+37, 61, 10.0)
    mark(yingpu_logo, None, 35, 26.5)
    line(80)
    label(heading, L, 121, 25, WHITE, "Noto-Medium")
    return 137

def page_end():
    global page_number
    line(790)
    label(f"《{title}》", L, 812, 9.4, SOFT, "Noto-Regular")
    label(f"{page_number:02d}", R, 812, 10, GOLD, align="right")
    cv.showPage()
    page_number += 1

def prepare(items, anchors, style=paragraph_style, width=None):
    available = width if width is not None else R-L-16
    rows = []
    for item in items:
        p = Paragraph(inline(item, anchors), style)
        _, height = p.wrap(available, H)
        rows.append((p, height))
    return rows

overview_style = ParagraphStyle(
    "Overview", parent=paragraph_style, fontSize=11.05, leading=19.8,
)

def split_row(row, width, available):
    parts = row[0].split(width, available)
    if len(parts) != 2:
        return None
    return tuple((part, part.wrap(width, H)[1]) for part in parts)


def overview_panel(items, anchors, top):
    left_padding = 27
    right_padding = 25
    vertical_padding = 23
    paragraph_gap = 14
    width = R-L-left_padding-right_padding
    fresh_height = limit - (137 + 7) - 2*vertical_padding
    layout = prepare(items, anchors, overview_style, width)
    while layout:
        rows = []
        height = 2*vertical_padding
        while layout:
            gap = paragraph_gap if rows else 0
            room = limit - top - height - gap
            row = layout[0]
            if row[1] <= room:
                rows.append(layout.pop(0))
                height += gap + row[1]
            elif row[1] > fresh_height and room >= 3*overview_style.leading:
                parts = split_row(row, width, room)
                if parts is None:
                    break
                first, layout[0] = parts
                rows.append(first)
                height += gap + first[1]
                break
            else:
                break
        if not rows:
            raise ValueError("A paragraph in the overview cannot fit the approved page format")
        cv.setFillColor(HexColor("#17120F"))
        cv.setStrokeColor(HexColor("#462F22"))
        cv.setLineWidth(0.55)
        cv.roundRect(L, H-top-height, R-L, height, 7, stroke=1, fill=1)
        baseline = top + vertical_padding
        for item, item_height in rows:
            item.drawOn(cv, L+left_padding, H-baseline-item_height)
            baseline += item_height + paragraph_gap
        if not layout:
            return top + height
        page_end()
        top = page_header("整稿综合判断（续）") + 7


def paragraph_at(row, top):
    p, height = row
    assert top + height <= limit, top + height
    p.drawOn(cv, L, H-top-height)
    return top + height + 17

def pillar_title(name, points, weight, top):
    label(name, L, top+17, 16.0, WHITE, "Noto-Medium")
    label(f"{points} / {weight}", R, top+17, 15.2, GOLD, align="right")
    return top + 35

def continued_pillar(name, points, weight):
    page_end()
    return pillar_title(f"{name}（续）", points, weight, page_header("尼科尔五维深度诊断"))


top = page_header("整稿综合判断")
top = overview_panel(overview, emphasis[0], top+7)
body_width = R-L-16
fresh_height = limit - (137 + 35)
first_row = prepare(pillars[0][3][:1], emphasis[1])[0]
first_height = first_row[1] if first_row[1] <= fresh_height else 3*paragraph_style.leading
if top + 23 + 49 + 35 + first_height <= limit:
    top += 23
    line(top)
    label("尼科尔五维深度诊断", L, top+33, 21.5, WHITE, "Noto-Medium")
    top += 49
else:
    page_end()
    top = page_header("尼科尔五维深度诊断")

for index, (name, points, weight, items) in enumerate(pillars):
    layout = prepare(items, emphasis[index+1])
    sep = 37 if index else 0
    first_height = layout[0][1] if layout[0][1] <= fresh_height else 3*paragraph_style.leading
    if top + sep + 35 + first_height > limit:
        page_end()
        top = page_header("尼科尔五维深度诊断")
    elif index:
        top += 8
        line(top)
        top += 29
    first_page = page_number
    top = pillar_title(name, points, weight, top)
    for row in layout:
        while row[1] > limit - top:
            if row[1] > fresh_height and limit - top >= 3*paragraph_style.leading:
                parts = split_row(row, body_width, limit - top)
                if parts is None:
                    raise ValueError(f"A paragraph cannot be split into pages in {name}")
                first, row = parts
                paragraph_at(first, top)
            top = continued_pillar(name, points, weight)
        top = paragraph_at(row, top)
    print(f"{name}: page {first_page:02d}-{page_number:02d}, ends at {top:.1f}")
page_end()
cv.save()

def clean(value):
    return re.sub(r"\s+", "", value.replace("**", ""))

reader = PdfReader(output)
pages = reader.pages
body_parts = []
bold_parts = []


def read_body(value, cm, tm, font, size):
    # All paragraph fonts share a size unused by headings and page furniture.
    if abs(size - paragraph_style.fontSize) < 0.01:
        body_parts.append(value)
        if font and "NotoSansSC-Bold" in str(font.get("/BaseFont", "")):
            bold_parts.append(value)


for index, page in enumerate(pages, 2):
    assert abs(float(page.mediabox.width)-W) < 0.01 and abs(float(page.mediabox.height)-H) < 0.01
    assert len(list(page.images)) == 2
    assert page.extract_text(visitor_text=read_body).rstrip().endswith(f"{index:02d}")
actual = clean("".join(body_parts))
required = [*overview, *(item for pillar in pillars for item in pillar[3])]
bold_text = clean("".join(bold_parts))
for part in required:
    if clean(part) not in actual:
        raise ValueError(f"Missing report paragraph in generated PDF: {part[:60]}")
for group in emphasis:
    for phrase in group:
        if clean(phrase) not in bold_text:
            raise ValueError(f"Missing selected emphasis in generated PDF: {phrase}")

print(f"Verified {len(pages)} pages, {len(required)} source paragraphs, and {len(bold_text)} bold characters")
