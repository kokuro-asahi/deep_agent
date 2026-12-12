"""Render the black-and-gold evaluation cover from a Markdown report."""
from argparse import ArgumentParser
from math import floor
from pathlib import Path
import re

from PIL import Image
from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas


WIDTH, HEIGHT = A4
FONT_DIRECTORY = Path(__file__).resolve().parent.parent / "assets" / "fonts"
REGULAR = "Noto-Regular"
MEDIUM = "Noto-Medium"
BACKGROUND = "#080809"
GOLD = "#E8CB80"
PALE = "#F1EFEA"
MUTED = "#C9C3B8"
CREDIT = "影谱独立评估 · 参照尼科尔评分标准"
RESPONSIBILITY_LINES = (
    "本报告由 AI 辅助生成，供剧本评估与改稿参考。",
    "重要创作判断请结合原稿并由人工复核。",
)
SCORE_PATTERN = re.compile(
    r"^(?:总分\s*[:：]?\s*)?(\d{1,3})\s*[/／]\s*100\s*[｜|]\s*"
    r"(?:评级\s*[:：]?\s*)?\[?([SABCD])\]?\s*档?\s*[·—–-]\s*(\S.*)$"
)
STAGE_PATTERN = re.compile(
    r"^[ \t]*(?:[-*][ \t]+)?\*\*(?:稿件阶段|稿件)[：:]?\*\*[ \t　]*[:：]?[ \t　]*(\S.+)$",
    re.MULTILINE,
)


def report_details(source):
    report = source.read_text(encoding="utf-8-sig")
    heading = re.search(r"^#[ \t]+(.+?)[ \t]*$", report, re.MULTILINE)
    if not heading:
        raise ValueError("The source must include a level-one report heading.")

    document_title = heading[1].strip()
    title = re.sub(r"\s*(?:电影)?剧本评估报告$", "", document_title)
    title = re.sub(r"\s+Script Evaluation(?: Report)?$", "", title, flags=re.IGNORECASE)
    title = title.removeprefix("《").removesuffix("》").strip()
    if not title:
        raise ValueError("The report heading must include the script title.")

    for line in report.splitlines():
        score_line = line.strip().removeprefix("**").removesuffix("**").strip()
        score = SCORE_PATTERN.fullmatch(score_line)
        if score:
            break
    else:
        raise ValueError("The source must include a total out of 100, tier, and verdict.")

    total, grade, verdict = score.groups()
    if int(total) > 100:
        raise ValueError("The report score must be between 0 and 100.")

    stage_line = STAGE_PATTERN.search(report)
    stage = stage_line[1].split("。", 1)[0].strip() if stage_line else ""
    return document_title, title, total, grade, verdict, stage


def text_width(value, face, size, tracking=0):
    return pdfmetrics.stringWidth(value, face, size) + max(0, len(value) - 1) * tracking


def fitted_size(value, nominal_size, max_width, tracking):
    width_at_one_point = pdfmetrics.stringWidth(value, MEDIUM, 1)
    available_space = max_width - (len(value) - 1) * tracking
    return min(nominal_size, floor(available_space / width_at_one_point))


def wrap(value, face, size, max_width, tracking=0):
    """Prefer word breaks for Latin text and keep closing punctuation with its text."""
    closing = "，。！？、；：）》】」』”’％,.!?;:)]"
    opening = "（《【「『“‘(["
    rows = []
    value = value.strip()
    while value:
        if text_width(value, face, size, tracking) <= max_width:
            rows.append(value)
            break
        end = 1
        while end < len(value) and text_width(value[:end + 1], face, size, tracking) <= max_width:
            end += 1
        if re.match(r"[A-Za-z0-9]", value[end - 1]) and re.match(r"[A-Za-z0-9]", value[end]):
            word_break = re.search(r"[A-Za-z0-9]+$", value[:end])
            if word_break and word_break.start():
                end = word_break.start()
        while end > 1 and (value[end] in closing or value[end - 1] in opening):
            end -= 1
        rows.append(value[:end].rstrip())
        value = value[end:].lstrip()
    return rows


def title_layout(title):
    main, dash, subtitle = title.partition("——")
    if dash and main.strip() and subtitle.strip():
        main, subtitle = main.strip(), dash + subtitle.strip()
        main_size = fitted_size(main, 70, 330, 3)
        subtitle_size = fitted_size(subtitle, 53, 350, 2.7)
        if main_size >= 44 and subtitle_size >= 38:
            return [(main, 44, 486, main_size, 3), (subtitle, 46, 550, subtitle_size, 2.7)]

    single_size = fitted_size(title, 99, 345, 8)
    if single_size >= 61:
        return [(title, 44, 543, single_size, 8)]

    for max_lines, preferred_size, min_size, width, first_line, step in (
        (2, 70, 42, 290, 486, 64),
        (3, 52, 29, 268, 448, 51),
        (4, 40, 20, 245, 406, 48),
    ):
        for size in range(preferred_size, min_size - 1, -1):
            rows = wrap(title, MEDIUM, size, width, 2)
            if len(rows) <= max_lines:
                last_line = first_line + (max_lines - 1) * step
                first = last_line - (len(rows) - 1) * step
                return [(row, 44, first + index * step, size, 2) for index, row in enumerate(rows)]
    raise ValueError("The script title is too long to fit this cover.")


def cover(source, academy, yingpu, output):
    document_title, title, total, grade, verdict, stage = report_details(source)
    pdfmetrics.registerFont(TTFont(REGULAR, str(FONT_DIRECTORY / "NotoSansSC-400.ttf")))
    pdfmetrics.registerFont(TTFont(MEDIUM, str(FONT_DIRECTORY / "NotoSansSC-500.ttf")))

    title_rows = title_layout(title)
    verdict_rows = wrap(verdict, MEDIUM, 15.5, 370)
    verdict_size = 15.5
    if len(verdict_rows) > 2:
        verdict_size = 12
        verdict_rows = wrap(verdict, MEDIUM, verdict_size, 370)
    if len(verdict_rows) > 2:
        raise ValueError("The verdict is too long to fit two cover lines.")
    stage_rows = wrap(stage, REGULAR, 13, 265)

    canvas = Canvas(str(output), pagesize=A4, pageCompression=1, pdfVersion=(1, 4))
    canvas.setTitle(document_title)
    canvas.setSubject(f"{CREDIT} · 学院标志 ©A.M.P.A.S.®")

    def beam(points, levels, anchor):
        canvas.saveState()
        path = canvas.beginPath()
        x, top = points[0]
        path.moveTo(x, HEIGHT - top)
        for x, top in points[1:]:
            path.lineTo(x, HEIGHT - top)
        path.close()
        canvas.clipPath(path, fill=0, stroke=0)
        canvas.setBlendMode("Screen")
        x1, y1, x2, y2 = anchor
        stops = [stop for stop, _ in levels]
        colors = [HexColor(shade) for _, shade in levels]
        canvas.linearGradient(x1, HEIGHT - y1, x2, HEIGHT - y2, colors, stops, extend=True)
        canvas.restoreState()

    def label(value, x, top, size, color, face=REGULAR, spacing=0):
        text = canvas.beginText(x, HEIGHT - top)
        text.setFont(face, size)
        text.setCharSpace(spacing)
        text.setFillColor(HexColor(color))
        text.textOut(value)
        canvas.drawText(text)

    def logo(path, x, top, height):
        with Image.open(path) as image:
            rgba = image.convert("RGBA")
            rgba.thumbnail((650, 650), Image.Resampling.LANCZOS)
            width = height * rgba.width / rgba.height
            canvas.drawImage(ImageReader(rgba), x, HEIGHT - top - height, width, height, mask="auto")

    canvas.setFillColor(HexColor(BACKGROUND))
    canvas.rect(0, 0, WIDTH, HEIGHT, fill=1, stroke=0)
    beam([(128, 113), (268, 113), (WIDTH + 15, 769), (WIDTH + 15, 842)],
         [(0, "#000000"), (0.29, "#1E1E1E"), (0.52, "#B8B8B8"),
          (0.65, "#CFCFCF"), (0.88, "#7F7F7F"), (1, "#454545")], (179, 120, 536, 755))
    beam([(277, 113), (409, 113), (WIDTH + 8, 712), (WIDTH + 8, 809)],
         [(0, "#000000"), (0.23, "#222222"), (0.52, "#A5A5A5"),
          (0.68, "#AFAFAF"), (1, "#555555")], (338, 119, 602, 750))
    beam([(WIDTH + 12, 200), (WIDTH + 12, 376), (304, HEIGHT), (278, HEIGHT)],
         [(0, "#272727"), (0.34, "#B9B9B9"), (0.57, "#C3C3C3"),
          (0.80, "#888888"), (1, "#292929")], (605, 216, 296, 842))

    logo(academy, 50, 43, 35.5)
    label("NICHOLL FELLOWSHIPS RUBRIC", 96, 55, 9.5, GOLD, MEDIUM, 1.36)
    label("奥斯卡尼科尔剧本评估报告", 96, 76, 13, PALE, MEDIUM)
    logo(yingpu, 468, 43, 33.8)

    _, _, top, size, _ = title_rows[0]
    stage_end = min(430, top - size - 15)
    for index, value in enumerate(stage_rows):
        baseline = stage_end - (len(stage_rows) - 1 - index) * 16
        label(value, 49, baseline, 13, MUTED)
    for value, x, baseline, title_size, tracking in title_rows:
        label(value, x, baseline, title_size, GOLD, MEDIUM, tracking)

    first_baseline = 601 if len(verdict_rows) == 1 else 592
    for index, value in enumerate(verdict_rows):
        label(value, 51, first_baseline + index * 20, verdict_size, PALE, MEDIUM)
    canvas.setStrokeColor(HexColor("#8E7547"))
    canvas.setLineWidth(0.5)
    canvas.line(51, HEIGHT - 635, 271, HEIGHT - 635)

    label(total, 46, 725, 73, GOLD, MEDIUM)
    number_width = pdfmetrics.stringWidth(total, MEDIUM, 73)
    label("/ 100", 51 + number_width, 724, 17, MUTED)
    label(f"{grade} 档", 51 + number_width + 63, 724, 17, PALE)
    label(CREDIT, 51, 779, 10.7, MUTED)
    for index, value in enumerate(RESPONSIBILITY_LINES):
        label(value, 51, 803 + index * 14, 9, MUTED)
    canvas.showPage()
    canvas.save()


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="UTF-8 Markdown report")
    parser.add_argument("academy", type=Path, help="academy PNG")
    parser.add_argument("yingpu", type=Path, help="white Yingpu PNG")
    parser.add_argument("output", type=Path, help="single-page cover PDF")
    args = parser.parse_args()
    try:
        cover(args.source, args.academy, args.yingpu, args.output)
    except (OSError, ValueError) as error:
        parser.exit(1, f"{parser.prog}: {error}\n")


if __name__ == "__main__":
    main()

