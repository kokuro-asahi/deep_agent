"""Render sections four through six of a Nicholl Markdown report."""

import argparse
from dataclasses import dataclass
from pathlib import Path
import re
from xml.sax.saxutils import escape

from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import Paragraph


PAGE_WIDTH, PAGE_HEIGHT = A4
LEFT, RIGHT = 48, PAGE_WIDTH - 48
WIDTH = RIGHT - LEFT
BODY_TOP, BODY_BOTTOM = 155, 774
PAPER, WHITE, BODY = "#0F0C0A", "#F5F0E8", "#DBD1C6"
GOLD, SOFT, RULE = "#EDC17F", "#B2A18F", "#503726"
PANEL, PANEL_EDGE = "#19130F", "#3E2A1D"
REGULAR, MEDIUM, BOLD = "Noto-Regular", "Noto-Medium", "Noto-Bold"
SECTIONS = re.compile(r"^##[ \t]+([一二三四五六])、[ \t]*(.+)$", re.M)
LIST_TITLE = re.compile(r"^[ \t]{0,3}\d+[.)][ \t]+\*\*([^*\n]+)\*\*[ \t]*", re.M)
GROUP_TITLE = re.compile(r"^###[ \t]+(P[012])(?=$|[\s：:—–-])[^\n]*$", re.M)


@dataclass
class Item:
    number: int
    title: str
    body: str
    locator: str = ""


@dataclass
class Tail:
    title: str
    retained_heading: str
    retained: list
    seed_note: str
    problem_heading: str
    problem_columns: list
    problems: list
    revision_heading: str
    groups: list
    gate_intro: str
    gates: list
    scope: list


def read_items(text):
    """Return any prose before the list and the ordered, titled Markdown items."""
    matches = list(LIST_TITLE.finditer(text))
    if not matches:
        return text.strip(), []
    items = []
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        items.append(Item(index + 1, match[1].strip(), text[match.end():end].strip()))
    return text[:matches[0].start()].strip(), items


def require_items(text, location):
    prefix, items = read_items(text)
    if prefix or not items:
        raise ValueError(f"{location}应使用带粗体标题的 Markdown 有序列表")
    return items


def read_table(text):
    rows = []
    for line in text.splitlines():
        if not line.strip():
            continue
        line = line.strip()
        if not line.startswith("|"):
            raise ValueError("第五节的评分问题表包含无法识别的行")
        cells = re.split(r"(?<!\\)\|", line.removeprefix("|").removesuffix("|"))
        rows.append([cell.strip().replace(r"\|", "|") for cell in cells])
    if len(rows) < 3 or any(len(row) != 3 for row in rows):
        raise ValueError("第五节的问题表应包含三列")
    if not all(re.fullmatch(r":?-{3,}:?", cell) for cell in rows[1]):
        raise ValueError("第五节的问题表缺少 Markdown 分隔行")
    return rows[0], [Item(index, title, body, locator)
                     for index, (title, locator, body) in enumerate(rows[2:], 1)]


def parse_tail(markdown):
    title = re.search(r"^#[ \t]+《(.+?)》.*剧本评估报告", markdown, re.M)
    matches = list(SECTIONS.finditer(markdown))
    sections = {}
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(markdown)
        if match[1] in sections:
            raise ValueError(f"报告出现重复的第{match[1]}节")
        text = markdown[match.end():end].strip()
        sections[match[1]] = (match[2].strip(), text)
    if title is None or any(key not in sections for key in "一四五六"):
        raise ValueError("报告缺少片名或第一、四、五、六节的标题")

    retained_heading, retained_text = sections["四"]
    problem_heading, problem_text = sections["五"]
    revision_heading, revision_text = sections["六"]
    fields = re.compile(r"^(?:[-*][ \t]+)?\*\*([^*\n]+)\*\*[：:\s]*([^\n]+)", re.M)
    scope = [(key, value.strip()) for key, value in fields.findall(sections["一"][1])
             if key in ("稿件阶段", "稿件", "阅读范围")]

    group_titles = list(GROUP_TITLE.finditer(revision_text))
    groups, gate_intro, gates = [], "", []
    problem_columns, seed_note = [], ""
    if group_titles:
        if [match[1] for match in group_titles] != ["P0", "P1", "P2"] or revision_text[:group_titles[0].start()].strip():
            raise ValueError("第六节应按 P0、P1、P2 排列三个改稿层级")
        retained = require_items(retained_text, "第四节")
        problem_columns, problems = read_table(problem_text)
        if not (3 <= len(retained) <= 6 and 3 <= len(problems) <= 5):
            raise ValueError("该版报告第四节应有 3–6 条写法，第五节应有 3–5 条问题")
        for index, match in enumerate(group_titles):
            end = group_titles[index + 1].start() if index + 1 < len(group_titles) else len(revision_text)
            heading = match[0].removeprefix("###").strip()
            groups.append((match[1], heading, require_items(revision_text[match.end():end], heading)))
    else:
        seed_note, retained = read_items(retained_text)
        problems = require_items(problem_text, "第五节")
        gate_intro, gates = read_items(revision_text)
        if not (len(retained) <= 2 and 2 <= len(problems) <= 3 and 3 <= len(gates) <= 4):
            raise ValueError("重建版应包含 0–2 条创意种子、2–3 条核心病灶和 3–4 条重建动作")
        if not gate_intro:
            raise ValueError("第六节缺少重建说明")
        if not retained and not seed_note:
            raise ValueError("第四节须保留作者的创意种子或相应说明")

    return Tail(title[1], retained_heading, retained, seed_note, problem_heading,
                problem_columns, problems, revision_heading, groups, gate_intro, gates, scope)


def load_fonts():
    directory = Path(__file__).resolve().parent.parent / "assets" / "fonts"
    for name, weight in ((REGULAR, 400), (MEDIUM, 500), (BOLD, 700)):
        pdfmetrics.registerFont(TTFont(name, str(directory / f"NotoSansSC-{weight}.ttf")))
    for name in (REGULAR, MEDIUM, BOLD):
        pdfmetrics.registerFontFamily(name, normal=name, bold=BOLD, italic=name, boldItalic=BOLD)


def paragraph(text, size=10.7, leading=18.3, color=BODY, font=REGULAR):
    blocks = re.split(r"\n[ \t]*\n", text.strip())
    content = []
    for block in blocks:
        block = re.sub(r"[ \t]*\n[ \t]*", " ", block)
        fragments = re.split(r"(\*\*[^*]+\*\*)", block)
        content.append("".join(f"<b>{escape(value[2:-2])}</b>"
                               if index % 2 else escape(value)
                               for index, value in enumerate(fragments)))
    style = ParagraphStyle("Tail", fontName=font, fontSize=size, leading=leading,
                           textColor=HexColor(color), wordWrap="CJK")
    return Paragraph("<br/><br/>".join(content), style)


def height(block, width):
    return block.wrap(width, PAGE_HEIGHT)[1]


class TailRenderer:
    def __init__(self, report, academy, yingpu, output, first_page):
        self.report = report
        self.academy = ImageReader(str(academy))
        self.yingpu = ImageReader(str(yingpu))
        self.canvas = Canvas(str(output), pagesize=A4, pageCompression=1, pdfVersion=(1, 4))
        self.canvas.setTitle(f"《{report.title}》剧本评估报告")
        self.number = first_page
        self.heading = ""
        self.body_top = BODY_TOP

    def label(self, text, x, y, size, color=WHITE, font=MEDIUM, align="left", spacing=0):
        width = pdfmetrics.stringWidth(text, font, size) + max(0, len(text) - 1) * spacing
        if align == "center":
            x -= width / 2
        if align == "right":
            x -= width
        line = self.canvas.beginText(x, PAGE_HEIGHT - y)
        line.setFont(font, size)
        line.setCharSpace(spacing)
        line.setFillColor(HexColor(color))
        line.textOut(text)
        self.canvas.drawText(line)

    def rule(self, x1, y1, x2, y2, tint=RULE, weight=0.48):
        self.canvas.setStrokeColor(HexColor(tint))
        self.canvas.setLineWidth(weight)
        self.canvas.line(x1, PAGE_HEIGHT - y1, x2, PAGE_HEIGHT - y2)

    def pane(self, x, y, width, height, fill=PANEL):
        self.canvas.setFillColor(HexColor(fill))
        self.canvas.setStrokeColor(HexColor(PANEL_EDGE))
        self.canvas.setLineWidth(0.45)
        self.canvas.roundRect(x, PAGE_HEIGHT - y - height, width, height, 6, stroke=1, fill=1)

    def dot(self, x, y, radius, color):
        self.canvas.setFillColor(HexColor(color))
        self.canvas.circle(x, PAGE_HEIGHT - y, radius, fill=1, stroke=0)

    def ornament(self, x, y, muted=False):
        self.canvas.setStrokeColor(HexColor("#36281C" if muted else "#573D29"))
        self.canvas.setLineWidth(0.55)
        for radius in (19, 24, 29):
            cy = PAGE_HEIGHT - y
            self.canvas.arc(x - radius, cy - radius, x + radius, cy + radius,
                            startAng=40 if muted else 30, extent=139)
        self.dot(x + 15, y - 23, 1.1, "#6B4D32")

    def logo(self, image, x, y, height):
        iw, ih = image.getSize()
        width = height * iw / ih
        self.canvas.drawImage(image, RIGHT - width if x is None else x,
                              PAGE_HEIGHT - y - height, width, height, mask="auto")

    def draw(self, block, x, top, width):
        tall = height(block, width)
        block.drawOn(self.canvas, x, PAGE_HEIGHT - top - tall)
        return top + tall

    def start(self, heading, bookmark=None, *, continued=False):
        self.heading = heading
        shown_title = heading + "（续）" if continued else heading
        if bookmark:
            self.canvas.bookmarkPage(bookmark)
            self.canvas.addOutlineEntry(heading, bookmark, level=0)
        self.canvas.setFillColor(HexColor(PAPER))
        self.canvas.rect(0, 0, PAGE_WIDTH, PAGE_HEIGHT, fill=1, stroke=0)
        self.logo(self.academy, LEFT, 36, 26)
        self.label("NICHOLL FELLOWSHIPS RUBRIC", LEFT + 37, 46, 8, GOLD, spacing=1.02)
        self.label("奥斯卡尼科尔剧本评估报告", LEFT + 37, 61, 10)
        self.logo(self.yingpu, None, 35, 26.5)
        self.rule(LEFT, 80, RIGHT, 80)
        room = WIDTH - 72
        if pdfmetrics.stringWidth(shown_title, MEDIUM, 23) <= room:
            self.label(shown_title, LEFT, 122, 23)
            self.body_top = BODY_TOP
        else:
            title = paragraph(shown_title, 23, 28, WHITE, MEDIUM)
            self.body_top = max(BODY_TOP, self.draw(title, LEFT, 98, room) + 24)
        self.ornament(RIGHT - 32, 123)
        return self.body_top

    def end(self, art_after=None):
        if art_after is not None and art_after < 635:
            upper, lower = max(art_after + 36, 633), 765
            for offset, shade in ((0, "#1C1510"), (23, "#211811"), (45, "#1A1410")):
                point = RIGHT - 93 + offset
                path = self.canvas.beginPath()
                path.moveTo(point - 67, PAGE_HEIGHT - lower)
                path.lineTo(point - 53, PAGE_HEIGHT - lower)
                path.lineTo(point + 18, PAGE_HEIGHT - upper)
                path.lineTo(point + 10, PAGE_HEIGHT - upper)
                path.close()
                self.canvas.setFillColor(HexColor(shade))
                self.canvas.drawPath(path, fill=1, stroke=0)
            self.ornament(RIGHT - 34, lower - 27, muted=True)
        self.rule(LEFT, 790, RIGHT, 790)
        title = f"《{self.report.title}》"
        measured = pdfmetrics.stringWidth(title, REGULAR, 9.4)
        size = min(9.4, 9.4 * (WIDTH - 60) / max(measured, 1))
        self.label(title, LEFT, 812, size, SOFT, REGULAR)
        self.label(f"{self.number:02d}", RIGHT, 812, 10, GOLD, align="right")
        self.canvas.showPage()
        self.number += 1

    def next_page(self):
        self.end()
        return self.start(self.heading, continued=True)

    def flow(self, block, x, top, width):
        """Split long paragraphs across pages, preserving the original words."""
        while height(block, width) > BODY_BOTTOM - top:
            available = BODY_BOTTOM - top
            pieces = block.split(width, available) if available > 0 else []
            if pieces:
                self.draw(pieces[0], x, top, width)
                block = pieces[1]
            elif top <= self.body_top:
                raise ValueError("正文无法在可用页宽内排版")
            top = self.next_page()
        return self.draw(block, x, top, width)

    def cards(self, items, top):
        columns = 2 if len(items) > 2 else 1
        gap = 21
        width = (WIDTH - (columns - 1) * gap) / columns
        inner = width - 36
        for offset in range(0, len(items), columns):
            row = items[offset:offset + columns]
            parts = [(paragraph(item.title, 13, 18.8, WHITE, BOLD),
                      paragraph(item.body, 10.65, 18.4)) for item in row]
            tall = max(161 if columns == 2 else 160,
                       max(76 + height(heading, inner) + height(body, inner) for heading, body in parts))
            if tall > BODY_BOTTOM - self.body_top:
                top = self.timeline(row, top, boxed=True, gap=gap, numbered=True) + gap
                continue
            if top + tall > BODY_BOTTOM:
                top = self.next_page()
            for index, (item, (heading, body)) in enumerate(zip(row, parts)):
                x = LEFT + index * (width + gap)
                self.pane(x, top, width, tall)
                self.label(f"{item.number:02d}", x + 18, top + 30, 11.6, GOLD)
                self.ornament(x + width - 34, top + 34, muted=True)
                after = self.draw(heading, x + 18, top + 49, inner)
                self.draw(body, x + 18, after + 9, inner)
            top += tall + gap
        return top - gap

    def timeline(self, items, top, *, boxed=False, gap=18, numbered=False):
        x = LEFT + 32
        width = RIGHT - x - (16 if boxed else 14)
        previous_anchor = None
        last_bottom = top
        for item in items:
            heading = paragraph(item.title, 13.15, 19, WHITE, BOLD)
            locator = paragraph(item.locator, 9.8, 15, GOLD, MEDIUM) if item.locator else None
            body = paragraph(item.body, 10.7, 18)
            header_height = height(heading, width) + (height(locator, width) + 5 if locator else 0)
            padding = 9 if boxed else 0
            tall = padding + header_height + 7 + height(body, width) + (14 if boxed else 3)
            fits_whole = tall <= BODY_BOTTOM - self.body_top
            minimum = tall if fits_whole else min(tall, padding + header_height + 42)
            if top + minimum > BODY_BOTTOM:
                top = self.next_page()
                previous_anchor = None
            if boxed and top + tall <= BODY_BOTTOM:
                self.pane(LEFT + 17, top - 1, WIDTH - 17, tall + 1, "#17120F")
            anchor = top + 11
            if previous_anchor is not None:
                self.rule(LEFT + 6, previous_anchor, LEFT + 6, anchor, "#775236", 0.65)
            if numbered:
                self.dot(LEFT + 6, anchor, 7.4, "#574027")
                self.label(str(item.number), LEFT + 6, anchor + 2.7, 7.8, GOLD, align="center")
            else:
                self.dot(LEFT + 6, anchor, 4.3, "#7B5637")
                self.dot(LEFT + 6, anchor, 2.1, GOLD)
            page_before = self.number
            text_y = self.flow(heading, x, top + padding, width)
            if locator:
                text_y = self.flow(locator, x, text_y + 5, width)
            text_y = self.flow(body, x, text_y + 7, width)
            last_bottom = top + tall if self.number == page_before else text_y + 8
            previous_anchor = anchor if self.number == page_before else None
            top = last_bottom + gap
        return last_bottom

    def scope_note(self, top):
        if not self.report.scope:
            return top
        top += 24
        if top + 63 > BODY_BOTTOM:
            top = self.next_page()
        self.rule(LEFT, top, RIGHT, top)
        top += 16
        for key, value in self.report.scope:
            detail = paragraph(value, 9.3, 14, SOFT)
            detail_height = height(detail, WIDTH - 85)
            if detail_height > BODY_BOTTOM - top and top > self.body_top + 20:
                top = self.next_page()
            self.label(key, LEFT, top + 10, 9.5, GOLD)
            top = self.flow(detail, LEFT + 85, top - 1, WIDTH - 85) + 8
        return top

    def sequence(self, top, active):
        center, span = LEFT + 7, 76
        for index, key in enumerate(("P0", "P1", "P2")):
            x = center + index * span
            if index:
                self.rule(x - span + 8, top, x - 8, top, "#775236", 0.65)
            self.dot(x, top, 5.2, "#997044" if key == active else "#694B34")
            self.dot(x, top, 2.6, GOLD if key == active else "#BA946A")
            self.label(key, x + 13, top + 3, 10, GOLD if key == active else SOFT)
        return top + 24

    def level(self, heading, items, top):
        title = paragraph(heading, 14.2, 20, WHITE, BOLD)
        if top + height(title, WIDTH) + 89 > BODY_BOTTOM:
            top = self.next_page()
        top = self.draw(title, LEFT, top, WIDTH)
        return self.timeline(items, top + 14)

    def render(self):
        data = self.report
        top = self.start(data.retained_heading, "section-four")
        if data.seed_note:
            top = self.flow(paragraph(data.seed_note), LEFT, top, WIDTH)
            if data.retained:
                top += 22
        if data.retained:
            top = self.cards(data.retained, top)
        self.end(top)

        top = self.start(data.problem_heading, "section-five")
        if data.problem_columns:
            headers = paragraph("  ·  ".join(data.problem_columns), 9.5, 15, GOLD, MEDIUM)
            top = self.draw(headers, LEFT + 31, top + 3, WIDTH - 31) + 21
        top = self.timeline(data.problems, top, boxed=True, gap=23)
        self.end(top)

        top = self.start(data.revision_heading, "section-six")
        if data.groups:
            p0, p1, p2 = data.groups
            top = self.level(p0[1], p0[2], self.sequence(top + 15, p0[0]) + 8)
            self.end(top)
            top = self.start(data.revision_heading)
            top = self.level(p1[1], p1[2], self.sequence(top + 10, p1[0]) + 5) + 15
            if top + 122 > BODY_BOTTOM:
                top = self.next_page()
            else:
                self.rule(LEFT, top, RIGHT, top)
                top += 13
            top = self.level(p2[1], p2[2], top)
        else:
            intro = paragraph(data.gate_intro, 10.7, 18.4, WHITE)
            intro_height = max(65, height(intro, WIDTH - 32) + 26)
            if top + intro_height <= BODY_BOTTOM:
                self.pane(LEFT, top, WIDTH, intro_height)
            top = self.flow(intro, LEFT + 16, top + 13, WIDTH - 32) + 26
            first_count = (len(data.gates) + 1) // 2
            top = self.timeline(data.gates[:first_count], top, boxed=True, gap=24, numbered=True)
            self.end(top)
            top = self.start(data.revision_heading, continued=True)
            top = self.timeline(data.gates[first_count:], top + 16, boxed=True, gap=24, numbered=True)
        self.end(self.scope_note(top))
        self.canvas.save()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("academy", type=Path)
    parser.add_argument("yingpu", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("first_page", type=int)
    args = parser.parse_args()
    if args.first_page < 1:
        parser.error("first_page must be positive")
    try:
        report = parse_tail(args.source.read_text(encoding="utf-8-sig"))
        load_fonts()
        TailRenderer(report, args.academy, args.yingpu, args.output, args.first_page).render()
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
