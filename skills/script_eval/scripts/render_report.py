import argparse
from decimal import Decimal, ROUND_HALF_UP
from html import escape
from io import BytesIO
import json
from pathlib import Path
import re

from pypdf import PdfReader, PdfWriter
from reportlab.lib.colors import HexColor
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import BaseDocTemplate, Frame, PageBreak, PageTemplate, Paragraph
from reportlab.platypus.doctemplate import LayoutError

from report_common import (
    ASSETS, BOLD, CONTENT_WIDTH, COVER, INK, MARGIN, MUTED, PAGE_HEIGHT, PAGE_WIDTH,
    REGULAR, display_title, fixed_line, inner_chrome, labels, load_fonts,
)
from report_details import add_details
from report_overview import add_overview


SEATS = ("编剧", "导演", "制片", "宣传", "市场", "目标观众视角")
DIMENSIONS = (
    "类型完成度", "故事结构/节奏", "故事流畅度/逻辑性", "戏剧张力/感染力",
    "主角人物/人设", "主线人物关系", "情绪共鸣/离场感",
    "审查风险", "台词/名场面潜力", "社会热点/话题度",
)
BODY_DIMENSIONS = DIMENSIONS[:7]
RISK_DIMENSION = "审查风险"
BODY_PASS_MIN = 42
RISK_PASS_MIN = 6
NON_SCRIPT_CAPS = {
    "类型完成度": 3,
    "故事结构/节奏": 3,
    "台词/名场面潜力": 2,
}
STORY_FAILURE_CAPS = {
    "类型完成度": 4,
    "故事结构/节奏": 4,
    "故事流畅度/逻辑性": 4,
    "戏剧张力/感染力": 4,
}

SCREENPLAY = "电影剧本"
OUTLINE = "电影故事大纲"
PROJECT_PLAN = "电影项目策划案"
NON_SCRIPT = "尚未写成剧本"
STORY_FAILURE = "故事未成立"
MATERIAL_TYPES = {
    SCREENPLAY: SCREENPLAY,
    "电影文学剧本": SCREENPLAY,
    "剧本": SCREENPLAY,
    OUTLINE: OUTLINE,
    "电影大纲": OUTLINE,
    "故事大纲": OUTLINE,
    "大纲": OUTLINE,
    PROJECT_PLAN: PROJECT_PLAN,
    "电影策划案": PROJECT_PLAN,
    "项目策划案": PROJECT_PLAN,
}


def unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"JSON 字段重复：{key}")
        result[key] = value
    return result


def nonempty(value, label):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} 需要非空文本")
    return value.strip()


def optional_text(raw, field):
    value = raw.get(field, "")
    if not isinstance(value, str):
        raise ValueError(f"{field} 需要文本")
    return value.strip()


def overview_sentence(raw, field, fallback, limit, label):
    explicit = " ".join(optional_text(raw, field).split())
    if explicit:
        if len(explicit) > limit:
            raise ValueError(f"{label}建议用一句话表达，最多 {limit} 个字符")
        return explicit

    # Reports created before the short fields existed keep their full text
    # on the detailed pages. Use their opening sentence for the overview.
    legacy = " ".join(fallback.split())
    first = re.split(r"(?<=[。！？!?])", legacy, maxsplit=1)[0]
    if len(first) <= limit:
        return first
    return first[:limit - 1].rstrip("，、；： ") + "…"


def text_list(raw, field, minimum=0, maximum=None):
    items = raw.get(field)
    if not isinstance(items, list) or len(items) < minimum or (maximum is not None and len(items) > maximum):
        limits = f"{minimum}–{maximum} 项" if maximum is not None else "列表"
        raise ValueError(f"{field} 需要{limits}")
    return [nonempty(value, field) for value in items]


def average(values, places):
    return (Decimal(sum(values)) / len(values)).quantize(Decimal(places), rounding=ROUND_HALF_UP)


def normalize_bottom_line(data, material_type):
    if not isinstance(data, dict):
        raise ValueError("bottom_line 需要 JSON 对象")
    result = {
        key: nonempty(data.get(key), f"bottom_line.{key}")
        for key in ("form", "story", "basis")
    }
    forms = (SCREENPLAY, NON_SCRIPT) if material_type == SCREENPLAY else (material_type,)
    story_results = ("故事成立", STORY_FAILURE)
    if material_type != SCREENPLAY:
        story_results += ("故事信息不足",)
    for key, choices in (("form", forms), ("story", story_results)):
        if result[key] not in choices:
            raise ValueError(f"bottom_line.{key} 可填写 {'、'.join(choices)}")
    return result


def normalize_revision_plan(raw, priorities):
    if "revision_plan" in raw:
        plan = raw["revision_plan"]
        if not isinstance(plan, dict):
            raise ValueError("revision_plan 需要 JSON 对象")
        overall = nonempty(plan.get("overall"), "revision_plan.overall")
        source_items = plan.get("items")
        if not isinstance(source_items, list) or not source_items:
            raise ValueError("revision_plan.items 需要非空列表")
        items = []
        for index, item in enumerate(source_items, 1):
            label = f"revision_plan.items 第 {index} 项"
            if not isinstance(item, dict):
                raise ValueError(f"{label}需要 JSON 对象")
            items.append({
                key: nonempty(item.get(key), f"{label}.{key}")
                for key in ("title", "location", "problem", "rewrite", "check")
            })
        return {"overall": overall, "items": items}

    # Keep rewrite guidance from reports that used the former evidence section.
    source_evidence = raw.get("evidence", [])
    if not isinstance(source_evidence, list):
        raise ValueError("evidence 需要列表")
    items = []
    for item in source_evidence:
        if not isinstance(item, dict):
            raise ValueError("evidence 的每项需要一个 JSON 对象")
        items.append({
            "title": nonempty(item.get("location"), "evidence.location"),
            "problem": nonempty(item.get("observation"), "evidence.observation"),
            "rewrite": nonempty(item.get("revision"), "evidence.revision"),
        })
    return {"overall": "\n".join(priorities), "items": items} if items else None


def normalize(raw):
    if not isinstance(raw, dict):
        raise ValueError("报告数据必须是 JSON 对象")
    report = {
        field: nonempty(raw.get(field), field)
        for field in (
            "project_title", "material_type", "evaluation_date", "summary", "positioning",
            "chief_judgment", "development", "greenlight",
        )
    }
    material_type = MATERIAL_TYPES.get(report["material_type"])
    if material_type is None:
        raise ValueError("material_type 需要电影剧本、电影故事大纲或电影项目策划案")
    # Legacy JSON has no structured bottom-line judgment.
    bottom_line = None
    if "bottom_line" in raw:
        bottom_line = normalize_bottom_line(raw["bottom_line"], material_type)
    report["bottom_line"] = bottom_line
    score_caps = {}
    if bottom_line:
        if bottom_line["form"] == NON_SCRIPT:
            score_caps.update(NON_SCRIPT_CAPS)
        if bottom_line["story"] == STORY_FAILURE:
            for dimension, limit in STORY_FAILURE_CAPS.items():
                score_caps[dimension] = min(score_caps.get(dimension, limit), limit)
    report["score_caps"] = score_caps
    report["one_line_summary"] = overview_sentence(
        raw, "one_line_summary", report["summary"], 80, "一句话总评"
    )
    for field in ("material_version", "ip_note"):
        report[field] = optional_text(raw, field)
    for field in ("strengths", "issues"):
        report[field] = text_list(raw, field, minimum=3, maximum=5)
    for field in ("priorities", "reevaluation", "risks"):
        report[field] = text_list(raw, field)

    source_judges = raw.get("judges")
    if not isinstance(source_judges, list) or len(source_judges) != len(SEATS):
        raise ValueError("judges 必须包含六席评委")
    by_role = {}
    for judge in source_judges:
        if not isinstance(judge, dict):
            raise ValueError("每位评委需要一个 JSON 对象")
        role = nonempty(judge.get("role"), "judge.role")
        if role not in SEATS or role in by_role:
            raise ValueError(f"席位未知或重复：{role}")
        scores = judge.get("evaluation_scores")
        if not isinstance(scores, dict) or set(scores) != set(DIMENSIONS):
            raise ValueError(f"{role} 需要且仅需要十项标准评分维度")
        for dimension, value in scores.items():
            if type(value) is not int or not 0 <= value <= 10:
                raise ValueError(f"{role} 的{dimension}需要 0–10 的整数")
            limit = score_caps.get(dimension, 10)
            if value > limit:
                raise ValueError(f"按底线封顶规则，{role}的「{dimension}」最高 {limit} 分")
        if material_type == OUTLINE and scores["台词/名场面潜力"] > 2:
            raise ValueError(f"{role} 的大纲台词/名场面潜力最高 2 分")
        opinion = nonempty(judge.get("opinion"), f"{role}.opinion")
        by_role[role] = {
            "role": role, "evaluation_scores": scores, "opinion": opinion,
            "one_line_opinion": overview_sentence(
                judge, "one_line_opinion", opinion, 60, f"{role}的一句话意见"
            ),
            "body_score": sum(scores[name] for name in BODY_DIMENSIONS),
            "overall_score": sum(scores.values()),
        }
        if "score_reasons" in judge:
            reasons = judge["score_reasons"]
            field = f"{role}.score_reasons"
            if not isinstance(reasons, dict) or set(reasons) != set(DIMENSIONS):
                raise ValueError(f"{field} 需要与 evaluation_scores 相同的十项评分维度")
            by_role[role]["score_reasons"] = {
                name: nonempty(reasons[name], f"{field}.{name}") for name in DIMENSIONS
            }

    report["judges"] = [by_role[seat] for seat in SEATS]
    if any("score_reasons" in judge for judge in report["judges"]):
        missing_reasons = [role for role in SEATS if "score_reasons" not in by_role[role]]
        if missing_reasons:
            raise ValueError(f"缺少评分依据字段 score_reasons 的席位：{'、'.join(missing_reasons)}")
    body_scores = [judge["body_score"] for judge in report["judges"]]
    risk_scores = [judge["evaluation_scores"][RISK_DIMENSION] for judge in report["judges"]]
    report["body_score"] = str(average(body_scores, "0.1"))
    report["risk_score"] = str(average(risk_scores, "0.1"))
    report["overall_score"] = int(average([judge["overall_score"] for judge in report["judges"]], "1"))
    report["body_pass_min"] = BODY_PASS_MIN
    report["risk_pass_min"] = RISK_PASS_MIN
    passed = (
        sum(body_scores) >= BODY_PASS_MIN * len(SEATS)
        and sum(risk_scores) >= RISK_PASS_MIN * len(SEATS)
    )
    report["grade"] = "达标" if passed else "未达标"
    dimension_rows = []
    for name in DIMENSIONS:
        values = [judge["evaluation_scores"][name] for judge in report["judges"]]
        dimension_rows.append({
            "name": name, "scores": values, "average": str(average(values, "0.1")),
        })
    report["dimension_rows"] = dimension_rows

    report["revision_plan"] = normalize_revision_plan(raw, report["priorities"])
    return report


def cover_project_name(canvas, value):
    style = ParagraphStyle(
        "cover_project", fontName=BOLD, fontSize=27.5, leading=30,
        wordWrap="CJK", textColor=HexColor(INK),
    )
    value = display_title(value)
    for size in (27.5, 24, 21, 18, 16, 14):
        style.fontSize = size
        style.leading = size * 1.1
        title = Paragraph(escape(value), style)
        _, height = title.wrap(467, 58)
        if height <= 58:
            title.drawOn(canvas, 59, 510 - height)
            return
    raise ValueError("项目名超出封面排版空间，请提供适合封面展示的项目名")


def cover_number(canvas, value, maximum, x):
    labels(canvas, value, x, 336, 62, "Helvetica-Bold")
    width = pdfmetrics.stringWidth(str(value), "Helvetica-Bold", 62)
    labels(canvas, f"/ {maximum}", x + width + 10, 338, 18, "Helvetica", MUTED)


def make_cover(report):
    buffer = BytesIO()
    c = Canvas(buffer, pagesize=(PAGE_WIDTH, PAGE_HEIGHT), pageCompression=1)
    title_color, grade_color = "#151B23", "#1F5693"
    labels(c, "影谱剧本评估agent", 68, 722, 21, BOLD, title_color)
    glyphs = pdfmetrics.getFont(COVER).face.charWidths
    cover_title = report["material_type"]
    title_font = COVER if all(ord(ch) in glyphs for ch in cover_title) else BOLD
    fixed_line(c, cover_title, 65, 644, 466, 62, 30, title_font, title_color)
    labels(c, "评估报告", 65, 572, 62, COVER, title_color)

    labels(c, "评估项目", 68, 521, 10.5, BOLD, grade_color)
    cover_project_name(c, report["project_title"])
    labels(c, "评估口径", 68, 443, 10.2, REGULAR, MUTED)
    fixed_line(c, cover_title, 127, 443, 139, 11, 9, BOLD)
    if report["material_version"]:
        labels(c, "稿件版本", 273, 443, 10.2, REGULAR, MUTED)
        fixed_line(c, report["material_version"], 332, 443, 195, 11, 9, BOLD)

    labels(c, "剧作本体分", 68, 398, 12.5, BOLD)
    labels(c, "综合分", 318, 398, 12.5, BOLD)
    cover_number(c, report["body_score"], 70, 66)
    cover_number(c, report["overall_score"], 100, 316)
    labels(c, "达标结论", 68, 282, 10.2, REGULAR, MUTED)
    labels(c, report["grade"], 170, 282, 11, BOLD, grade_color, "center")

    labels(c, "本报告由影谱 AI 出具。", 68, 92, 17.5, BOLD, "#EFF5F9")
    labels(c, "AI 以提交的稿件为依据，从剧作质量、观众体验、制作可行性、", 68, 68, 11.2, REGULAR, "#DAE7F3")
    labels(c, "市场与传播潜力及文本风险等维度开展评估。", 68, 51, 11.2, REGULAR, "#DAE7F3")
    labels(c, "评估结果仅供剧本修改、项目开发与立项研判参考。", 68, 28, 11.2, REGULAR, "#EFF5F9")
    c.showPage()
    c.save()
    buffer.seek(0)
    base = PdfReader(ASSETS / "cover-background.pdf").pages[0]
    base.merge_page(PdfReader(buffer).pages[0])
    return base


def make_inner(report):
    buffer = BytesIO()
    doc = BaseDocTemplate(buffer, pagesize=(PAGE_WIDTH, PAGE_HEIGHT), allowSplitting=1)
    doc.project_title = report["project_title"]
    frame = Frame(MARGIN, 65, CONTENT_WIDTH, 684, leftPadding=0, rightPadding=0,
                  topPadding=0, bottomPadding=0)
    doc.addPageTemplates(PageTemplate(id="内页", frames=[frame], onPage=inner_chrome))
    story = []
    add_overview(story, report)
    story.append(PageBreak())
    add_details(story, report)
    doc.build(story)
    buffer.seek(0)
    return PdfReader(buffer)


def render(report, output):
    load_fonts()
    writer = PdfWriter()
    writer.add_page(make_cover(report))
    inner = make_inner(report)
    for page in inner.pages:
        writer.add_page(page)
    writer.add_metadata({
        "/Title": f"{display_title(report['project_title'])}{report['material_type']}评估报告",
        "/Author": "影谱 AI",
        "/Subject": "稿件评估报告",
    })
    output.parent.mkdir(parents=True, exist_ok=True)
    buffer = BytesIO()
    writer.write(buffer)
    with output.open("xb") as handle:
        handle.write(buffer.getvalue())
    return len(writer.pages)


def main():
    parser = argparse.ArgumentParser(description="根据六席评估数据生成影谱 PDF 报告")
    parser.add_argument("data", type=Path, help="UTF-8 报告 JSON")
    parser.add_argument("output", type=Path, help="新的 .pdf 路径")
    parser.add_argument("--manifest", type=Path, help="新的交付清单路径，默认 <PDF文件名>.manifest.json")
    args = parser.parse_args()
    if args.output.suffix.lower() != ".pdf":
        parser.error("输出路径必须以 .pdf 结尾")
    if args.output.exists():
        parser.error("输出位置已有文件，请选择新的文件名")
    manifest_path = args.manifest or args.output.with_suffix(".manifest.json")
    if manifest_path.suffix.lower() != ".json" or manifest_path.resolve() == args.output.resolve():
        parser.error("交付清单路径必须为独立的 .json 文件")
    if manifest_path.exists():
        parser.error("交付清单位置已有文件，请选择新的文件名")
    try:
        with args.data.open(encoding="utf-8-sig") as file:
            data = json.load(file, object_pairs_hook=unique_keys)
        report = normalize(data)
        pages = render(report, args.output)
        files = [{"path": str(args.output.resolve())}]
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        with manifest_path.open("x", encoding="utf-8") as handle:
            json.dump({"version": 1, "files": files}, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
    except (ValueError, OSError, LayoutError) as error:
        parser.exit(1, f"报告生成失败：{error}\n")
    print(json.dumps({
        "status": "succeeded", "manifest_path": str(manifest_path.resolve()), "files": files,
        "path": str(args.output.resolve()), "pages": pages,
        "body_score": report["body_score"], "risk_score": report["risk_score"],
        "overall_score": report["overall_score"],
        "grade": report["grade"],
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
