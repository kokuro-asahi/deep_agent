"""Offline sandbox renderer. Keep detailed evidence in the companion file."""
import json
import math
import sys
from pathlib import Path
from xml.sax.saxutils import escape

from pypdf import PdfReader
from reportlab.graphics.shapes import Drawing, Line, Rect, String
from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from validate_tv_report import validate

ASSETS_DIR = Path(__file__).resolve().parents[1] / "assets"
FONTS_DIR = Path("/usr/local/share/fonts/deepagent")
BLUE = "#3456BC"
INK = "#203454"
BLOCKS = dict(ip="IP 及题材附加值", story="故事与产品特征", char="人物体系及其价值", struct="剧情结构与节奏")


def chrome(canvas, doc):
    canvas.saveState()
    cover = doc.page == 1
    if cover:
        canvas.setFillColor(INK)
        canvas.rect(0, 0, *A4, fill=1, stroke=0)
    else:
        canvas.setFont("Regular", 9)
        canvas.setFillColor(BLUE)
        canvas.drawRightString(548, 32, f"电视剧项目与剧本评估    /    {doc.page - 1:02}")
    logo = "yingpu-logo.png" if cover else "yingpu-logo-color.png"
    canvas.drawImage(str(ASSETS_DIR / logo), 48, 740 if cover else 24,
                     120 if cover else 65, 40 if cover else 20, mask="auto", preserveAspectRatio=True)
    canvas.restoreState()


def paragraph(text, size=10, color=INK, bold=False):
    style = ParagraphStyle("body", fontName="Bold" if bold else "Regular", fontSize=size,
                           leading=size*1.6, textColor=color, wordWrap="CJK", spaceAfter=6,
                           keepWithNext=bold and color == BLUE)
    return Paragraph(escape(str(text)).replace("\n", "<br/>"), style)


def network(graph):
    """Place core cast in the middle and draw the connections above the edge key."""
    nodes = sorted(graph["nodes"], key=lambda n: n["tier"] != "core")
    rows = math.ceil((len(nodes) - 1) / 2)
    height = max(120, rows * 37)
    drawing = Drawing(490, height)
    positions = {nodes[0]["id"]: (245, height / 2)}
    for side, x in enumerate((62, 428)):
        group = nodes[side + 1::2]
        for i, node in enumerate(group):
            positions[node["id"]] = x, height * (1 - (i + .5) / len(group))
    for edge in graph["edges"]:
        drawing.add(Line(*positions[edge["src"]], *positions[edge["dst"]],
                         strokeColor=HexColor(BLUE if edge["primary"] else "#ABBADD")))
    for node in nodes:
        x, y = positions[node["id"]]
        color = BLUE if node["tier"] == "core" else INK
        drawing.add(Rect(x-56, y-12, 112, 24, rx=8, ry=8,
                         fillColor=HexColor(color), strokeColor=None))
        name = node["name"]
        size = min(10, 102 / max(1, pdfmetrics.stringWidth(name, "Bold", 1)))
        drawing.add(String(x, y-3, name, fontName="Bold", fontSize=size,
                           fillColor=HexColor("#FFFFFF"), textAnchor="middle"))
    return drawing


def render(data, pdf):
    for font in ("Regular", "Bold"):
        pdfmetrics.registerFont(TTFont(font, str(FONTS_DIR / f"NotoSansSC-{font}.ttf")))
    doc = SimpleDocTemplate(str(pdf), pagesize=A4, leftMargin=42, rightMargin=42,
                            topMargin=46, bottomMargin=58, title=data["meta"]["title"])
    story = [Spacer(1, 200)]
    m, v, ov = data["meta"], data["verdict"], data["overview_report"]
    for text, size in [("电视剧项目与剧本综合评估报告", 14), (m["title"], 29),
                       (m["subtitle"], 14), (f'{v["total_score"]} 分 · {v["grade"]}', 22),
                       (v["policy_label"], 13), (m["basis_line"], 10)]:
        story.append(paragraph(text, size, "white", True))

    def section(title):
        story.extend([PageBreak(), paragraph(title, 19, BLUE, True)])

    def heading(title):
        story.append(paragraph(title, 12, BLUE, True))

    def body(*texts):
        story.extend(paragraph(t) for t in texts if t)

    def table(labels, rows, widths):
        cells = [[paragraph(t, 9, "white", True) for t in labels]]
        cells.extend([paragraph(t, 9) for t in row] for row in rows)
        story.append(Table(cells, colWidths=widths, repeatRows=1, splitInRow=1, style=TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), BLUE),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), ["#EFF4FF", "#FAFBFF"]),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ])))

    def points(title, items):
        if items:
            heading(title)
            for item in items:
                body(f'{item.get("head") or item["title"]}  ·  {item["body"]}')

    section("项目基本信息")
    body(m["sample_scope"], m["sample_note"])
    table(["项目", "内容"], [(r["label"], r["value"]) for r in data["basic_info"]], [118, 380])
    section("人物关系图")
    graph = data["character_map"]
    names = {n["id"]: n["name"] for n in graph["nodes"]}
    body("   ｜   ".join(f'{n["name"]} · {n["sub"]}' for n in graph["nodes"]))
    if graph["edges"] and len(names) <= 30:
        story.append(network(graph))
    if graph["edges"]:
        table(["人物", "关系与行动", "关联人物"],
              [(names[e["src"]], f'→  {e["top"]}\n{e["bot"]}', names[e["dst"]])
               for e in graph["edges"]], [100, 298, 100])
    else:
        body("当前材料未提供可确认的人物关系。")
    points("关键关系", graph["highlights"])
    section("综合评估与定档")
    body(v["overall_summary"], v["score_note"], v["policy_label"], v["revision_mode"])
    table(["板块", "得分", "简评"], [(label, f'{s["score"]}/{s["max"]}', s["note"])
          for key, label in BLOCKS.items() for s in [v["scores"][key]]], [130, 58, 310])
    for key, label in zip(("audience_pros", "audience_risks", "platform_pros", "platform_risks"),
                          ("观众视角 · 优势", "观众视角 · 风险", "平台视角 · 优势", "平台视角 · 风险")):
        points(label, data["perspectives"][key])
    section("故事与人物")
    for key in ("story_review", "char_review"):
        heading(ov[key]["headline"])
        body(*ov[key]["paragraphs"])
    table(["剧作标准", "判断", "说明"], [(r["item"], r["status"], r["note"])
          for r in ov["benchmarks_10"]], [150, 60, 288])
    section("结构与分集节奏")
    points("结构优势", ov["struct_pros"])
    points("结构问题", ov["struct_cons"])
    for ep in ov["episodes"]:
        heading(f'{ep["ep"]}  {ep["title"]}')
        body(ep["summary"], ep["rhythm"])
    section("市场与竞品")
    body(ov["market_temp"], *ov["policy_window"])
    for comp in ov["comps"]:
        heading(f'{comp["name"]}  {comp["year"]} · {comp["platform"]}')
        body(comp["performance"], comp["takeaway"])
    for key, label in zip("swot", ("优势", "劣势", "机会", "威胁")):
        points(label, ov["swot"][key])
    section("合规风险与修改路径")
    compliance = ov["compliance"]
    body(compliance["badge"].lstrip("🟢🟡🔴 "), *compliance["paragraphs"])
    for risk in compliance["items"]:
        heading(" · ".join(risk[k] for k in ("category", "location", "severity")))
        body(risk["solution"])
    section("修改方案")
    revisions = ov["revisions"]
    heading("第一批必改")
    body(revisions["batch1_intro"])
    for demo in revisions["demos"]:
        heading(demo["title"])
        body("原稿｜" + demo["before"], "改法｜" + demo["after"])
    points("第二批重点改", revisions["batch2"])
    points("第三批顺手修", revisions["batch3"])
    section("下一步工作")
    points("补充材料", ov["next_steps"]["materials"])
    points("需制片与商务线下核实事项", ov["next_steps"]["offline"])
    body(v["closing_summary"])
    for key, label in BLOCKS.items():
        a = data["appendix_tables"][key]
        section(f'{label}  ·  {a["score"]}/{a["max"]}')
        body(a["grade_note"], a["summary"])
        table(["分组", "项目", "评级", "分析"], [(r["group"], r["item"], r["rating"], r["analysis"])
              for r in a["rows"]], [72, 98, 65, 263])
    doc.build(story, onFirstPage=chrome, onLaterPages=chrome)


def write_companion_md(data: dict, md_out: Path):
    m = data["meta"]
    cmd = data["companion_md"]
    parts = [
        f"# 配套附卷｜{m['title'].replace('<br>', ' ')}（人物关系明细、供稿范围内的剧本剖解与信源留档）\n",
        f"> 本文件为主报告 PDF 的配套原始工作底稿（审稿范围：{m['sample_scope']}），完整保留全套人物关系明细表、供稿范围内的剧本剖解表及公开信息检索留档，供编剧与审核人员查证。\n",
        "\n---\n\n",
        "## 一、完整人物关系梳理表\n\n",
        cmd.get("character_relations_md", "").strip(),
        "\n\n---\n\n",
        "## 二、剧本剖解表（按实际供稿范围整理）\n\n",
        cmd.get("scene_dissection_md", "").strip(),
        "\n\n---\n\n",
        "## 三、公开信息检索信源留档\n\n",
        cmd.get("sources_md", "").strip(),
        "\n",
    ]
    md_out.parent.mkdir(parents=True, exist_ok=True)
    md_out.write_text("\n".join(parts), encoding="utf-8")


def main(source, directory):
    data = json.loads(source.read_text(encoding="utf-8"))
    errors, warnings = validate(data)
    if errors:
        sys.exit("\n".join(errors))
    directory.mkdir()
    pdf = directory / (directory.name + ".pdf")
    md = directory / (directory.name + "附卷.md")
    render(data, pdf)
    pages = len(PdfReader(pdf).pages)
    write_companion_md(data, md)
    files = [{"path": str(path)} for path in (pdf, md)]
    manifest = directory / "manifest.json"
    manifest.write_text(json.dumps({"version": 1, "files": files}, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(dict(status="succeeded", path=str(pdf), pages=pages, warnings=warnings,
                          files=files, manifest_path=str(manifest)), ensure_ascii=False))


if __name__ == "__main__":
    main(*map(Path, sys.argv[1:]))
