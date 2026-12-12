"""Render an approved 影谱剧本评估 v2.2 Markdown report to PDF."""

from argparse import ArgumentParser
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from math import cos, sin, tau
from pathlib import Path
import json
import re
from tempfile import TemporaryDirectory
import unicodedata
from xml.sax.saxutils import escape

from PIL import Image
from pypdf import PdfReader, PdfWriter
from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import (
    BaseDocTemplate, CondPageBreak, Flowable, Frame,
    PageBreak, PageTemplate, Paragraph, Spacer, Table, TableStyle,
)

from render_cover import ChineseBodyParagraph, GRADE_COLORS, render_cover


ASSETS = Path(__file__).resolve().parent.parent / "assets"
W, H = A4
L, R = 48, W - 48
WIDTH = R - L

# Yingpu v2.2 palette
PAPER = "#FFFFFF"
PANEL = "#EFF5FF"
PANEL_SOFT = "#F4F8FD"
INK = "#14253B"
BODY = "#2D4258"
MUTED = "#5A728A"
BLUE = "#205EAC"
BRIGHT_BLUE = "#2E78DA"
RULE = "#D6E3F0"
LIGHT_TEAL = "#EAF8F9"
TEAL = "#007F8D"
BRIGHT_TEAL = "#15A6B1"
BENCH_AMBER = "#D97706"
BENCH_BG = "#FFFBEB"
BENCH_BORDER = "#F59E0B"
BENCH_TEXT = "#B45309"
ALERT_RED = "#B83B2E"
ALERT_BG = "#FDF2F0"
ALERT_BORDER = "#EBC4BE"

REG = "YingpuInteriorRegular"
MED = "YingpuInteriorMedium"
BOLD = "YingpuInteriorBold"

# Canonical 10 pure-dramaturgy dimensions (uniform 0–10 integer scale, weighted to 100)
DIMS_SPEC = (
    ("故事前提与类型体验", 10, False),
    ("结构与因果", 15, True),
    ("冲突升级与代价", 10, False),
    ("高潮与结局", 10, False),
    ("人物与核心关系", 15, True),
    ("人物弧与情感进展", 10, False),
    ("信息设计与叙事视角", 10, False),
    ("节奏、场景与对白", 10, False),
    ("主题与作者视角", 5, False),
    ("电影化叙事", 5, False),
)
DIMS = tuple(item[0] for item in DIMS_SPEC)
WEIGHTS = tuple(item[1] for item in DIMS_SPEC)
DIM_MAX = 10

# 4 visual blocks holding the 10 independent dimensions
BLOCKS_SPEC = (
    ("板块一 · 故事骨架", "故事骨架", (0, 1, 2, 3), 45),
    ("板块二 · 人物引擎", "人物引擎", (4, 5), 25),
    ("板块三 · 叙事技法", "叙事技法", (6, 7), 20),
    ("板块四 · 立意与影像", "立意影像", (8, 9), 10),
)

GRADE_TAGLINES = {
    "S 档": "标杆成稿 · 可直接立项投拍",
    "A 档": "扎实可拍 · 局部精修",
    "B 档": "有开发潜力 · 需结构性大改",
    "C 档": "根基不稳 · 退回大纲重塑",
    "D 档": "未达电影成稿基准 · 建议推倒重立",
}

FORBIDDEN_LEAKS = (
    (r"触发第\s*[1-6一二三四五六]\s*条红线", "正文不得泄露后台红线编号，请改用具体场次问题说明"),
    (r"依规则封顶\s*\d+\s*分", "正文不得泄露后台封顶规则，请直接说明剧作问题"),
    (r"15\s*分主项", "正文不得出现“15分主项”等评分表考纲词"),
    (r"后台红线", "正文不得出现“后台红线”等系统词"),
    (r"双水位(?:落槌)?|(?:三把)?底盘尺子|验明正身|承重主梁|承重柱|戏剧引擎|三步\s*X\s*光",
     "正文不得出现生造框架黑话，请改用平实的编剧大白话表达"),
    (r"最硬的?底牌|最致命的?断层", "正文不得使用套话模板句式，请改用自然表达"),
)


def clean(value: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", value.replace("**", "")))


def require(condition, message: str) -> None:
    if not condition:
        raise ValueError(message)


def blocks(value: str) -> list[str]:
    return [re.sub(r"\s*\n\s*", "", text) for text in re.split(r"\n\s*\n", value.strip()) if text.strip()]


def fmt_dec(val: Decimal) -> str:
    return f"{val:.1f}"


def compute_weighted(scores: list[int | None]) -> tuple[list[Decimal | None], Decimal | None, int | None]:
    weighted: list[Decimal | None] = []
    for score, weight in zip(scores, WEIGHTS, strict=True):
        if score is None:
            weighted.append(None)
        else:
            weighted.append((Decimal(score) * Decimal(weight) / Decimal(10)).quantize(Decimal("0.1")))
    if all(w is not None for w in weighted):
        exact_sum = sum(weighted, Decimal("0.0"))
        total_int = int(exact_sum.quantize(Decimal("1"), rounding=ROUND_HALF_UP))
        return weighted, exact_sum, total_int
    return weighted, None, None


def compute_grade(scores: list[int | None], total: int | None, track: str) -> tuple[str, str]:
    if total is None:
        return "待定", "稿件信息待补全"
    if track == "B":
        return "D 档", GRADE_TAGLINES["D 档"]

    p_struct = scores[1]
    p_rel = scores[4]
    assert p_struct is not None and p_rel is not None
    min_pillar = min(p_struct, p_rel)
    min_all = min(s for s in scores if s is not None)

    if total >= 88:
        tier = "S"
    elif total >= 76:
        tier = "A"
    elif total >= 62:
        tier = "B"
    elif total >= 48:
        tier = "C"
    else:
        tier = "D"

    order = ["D", "C", "B", "A", "S"]
    idx = order.index(tier)

    if idx == 4 and not (min_pillar >= 9 and min_all >= 6):
        idx = 3
    if idx == 3 and not (min_pillar >= 7 and min_all >= 5):
        idx = 2
    if min_pillar < 7:
        idx = min(idx, 2)
    if min_pillar < 5:
        idx = min(idx, 1)

    code = f"{order[idx]} 档"
    return code, GRADE_TAGLINES[code]


@dataclass
class Positioning:
    headline: str
    opening: list[str]
    rulers: list[tuple[str, str]]
    closing: list[str]


@dataclass
class DimDetail:
    overview: str
    issues: list[tuple[str, str]]


@dataclass
class RevisionBlock:
    kind: str
    title: str
    items: list[list[str]]


@dataclass
class Review:
    title: str
    fields: dict[str, str]
    grade_code: str
    grade_tagline: str
    overall_eval: str
    verdict: str
    total: int | None
    exact_sum: Decimal | None
    scores: list[int | None]
    weighted: list[Decimal | None]
    judgments: list[str]
    positioning: Positioning
    pros_title: str
    pros_items: list[list[str]]
    cons_title: str
    cons_items: list[list[str]]
    diagnosis: list[DimDetail]
    track: str
    revisions: list[RevisionBlock]


def named_blocks(section: str) -> list[tuple[str, str]]:
    headings = list(re.finditer(r"^###[ \t]+([^\n]+)(?:\n|$)", section, re.M))
    require(not headings or not section[:headings[0].start()].strip(), "小标题前存在未归入小节的正文")
    ends = [h.start() for h in headings[1:]] + [len(section)]
    return [(h[1].strip(), section[h.end():end].strip()) for h, end in zip(headings, ends, strict=True)]


def revision_paragraphs(text: str) -> list[str]:
    with_breaks = re.sub(r"\n(?=[ \t]*(?:[-+*]|\d+[.)])[ \t]+)", "\n\n", text)
    return blocks(with_breaks)


def numbered_items(body: str, title: str, minimum: int, maximum: int) -> list[list[str]]:
    entries = list(re.finditer(r"^(\d+)\.[ \t]+", body, re.M))
    if not entries:
        require(minimum == 0, f"「{title}」须有 {minimum}–{maximum} 条编号条目")
        return [blocks(body)] if body.strip() else []
    require(minimum <= len(entries) <= maximum, f"「{title}」须有 {minimum}–{maximum} 条编号条目")
    require(not body[:entries[0].start()].strip(), f"「{title}」的正文须归入编号条目")
    ends = [entry.start() for entry in entries[1:]] + [len(body)]
    items = []
    for i, (entry, end) in enumerate(zip(entries, ends, strict=True), 1):
        match = re.fullmatch(r"\*\*([^*\n]+)\*\*[：:\s]*(.+)", body[entry.end():end].strip(), re.S)
        require(int(entry[1]) == i and match and match[2].strip(),
                f"「{title}」须从 1 连续编号，按「1. **标题** 正文」填写")
        texts = revision_paragraphs(match[2])
        items.append([f"{i}. **{match[1].strip()}**　{texts[0]}", *texts[1:]])
    return items


def parse_positioning(headline: str, body: str) -> Positioning:
    require(len(headline.strip()) >= 6, "「剧本定位」主标题须为完整的定性短语")
    lines = body.splitlines()
    bullet_indices = [i for i, ln in enumerate(lines) if re.match(r"^\s*[-*]\s+\*\*", ln)]
    require(len(bullet_indices) == 3, "「剧本定位」须包含 3 条基本面实证（推进逻辑、人物角色、单场增量）")
    first_b = bullet_indices[0]
    last_b = bullet_indices[-1]
    end_b = last_b + 1
    while end_b < len(lines) and lines[end_b].strip() and not re.match(r"^\s*[-*]\s+", lines[end_b]):
        end_b += 1

    opening = blocks("\n".join(lines[:first_b]))
    closing = blocks("\n".join(lines[end_b:]))
    require(opening, "「剧本定位」三条实证前须先写清剧本外观与实际内核的对照分析")
    require(closing, "「剧本定位」末尾须分两层落判：先说清作为创意值不值得留，再说清当前文本能不能开机")

    ruler_chunk = "\n".join(lines[first_b:end_b])
    raw_bullets = re.findall(r"^\s*[-*]\s+\*\*([^*\n]+)\*\*[：:\s]*(.+?)(?=^\s*[-*]\s+\*\*|\Z)",
                             ruler_chunk, re.M | re.S)
    require(len(raw_bullets) == 3, "「剧本定位」的三条实证须按「- **推进逻辑** 正文」格式填写")
    expected_keys = ["推进逻辑", "人物角色", "单场增量"]
    rulers = []
    for (k, v), exp in zip(raw_bullets, expected_keys, strict=True):
        k_clean = k.strip().rstrip("：:")
        require(k_clean == exp, f"「剧本定位」三条实证顺序须为推进逻辑、人物角色、单场增量（当前为「{k_clean}」）")
        rulers.append((k_clean, re.sub(r"\s*\n\s*", "", v.strip())))
    return Positioning(headline.strip(), opening, rulers, closing)


def parse_dim_detail(title: str, body: str) -> DimDetail:
    lines = body.splitlines()
    bullet_starts = [i for i, ln in enumerate(lines) if re.match(r"^\s*[-*]\s+\*\*", ln)]
    if bullet_starts:
        ov_text = "\n".join(lines[:bullet_starts[0]]).strip()
        bullet_chunk = "\n".join(lines[bullet_starts[0]:]).strip()
    else:
        ov_text = body.strip()
        bullet_chunk = ""

    ov_paras = blocks(ov_text)
    require(ov_paras, f"「{title}」缺少综述段落")
    overview = " ".join(ov_paras)
    overview = re.sub(r"^(?:\*\*)?综述(?:\*\*)?[：:\s]*", "", overview).strip()
    require(overview, f"「{title}」综述内容不能为空")

    issues: list[tuple[str, str]] = []
    if bullet_chunk:
        raw_issues = re.findall(
            r"^\s*[-*]\s+\*\*([^*\n]+)\*\*[：:\s]*(.+?)(?=^\s*[-*]\s+\*\*|\Z)",
            bullet_chunk, re.M | re.S,
        )
        for head, text in raw_issues:
            h_clean = head.strip().rstrip("：:")
            t_clean = re.sub(r"\s*\n\s*", "", text.strip())
            if h_clean and t_clean:
                issues.append((h_clean, t_clean))
    require(len(issues) >= 1, f"「{title}」须至少包含 1 条带场次号的「问题细则」列表项（- **短标题（第X场）**：…）")
    return DimDetail(overview, issues)


def parse_revisions(sec_title: str, section: str, *, require_p0: bool) -> tuple[str, list[RevisionBlock]]:
    headings = named_blocks(section)
    names = [t for t, _ in headings]
    is_track_b = ("重建" in sec_title) or ("为什么要重建" in names) or ("熔断说明" in names)
    if is_track_b:
        require(sec_title == "五、重建前置门槛", "重建轨第五节标题须为「五、重建前置门槛」")
        track = "B"
        reason_key = "熔断说明" if ("熔断说明" in names and "为什么要重建" not in names) else "为什么要重建"
        definitions = (
            (reason_key, "breaker", None, True),
            ("可留作重写的创意种子", "seed", (0, 2), True),
            ("从零立戏前置动作", "gate", (3, 4), True),
        )
    else:
        track = "A"
        definitions = (
            ("整体动刀顺序", "overall", None, True),
            ("P0 核心必改", "p0", (1, 2), require_p0),
            ("P1 重点提升", "p1", (1, 2), False),
            ("P2 局部打磨", "p2", (0, 2), False),
        )
    expected = [title for title, _, _, req in definitions if req or title in names]
    require(names == expected, f"第五节须按顺序包含：{'、'.join(expected)}")
    body_map = dict(headings)
    revisions: list[RevisionBlock] = []
    for title, kind, limits, req in definitions:
        if title not in body_map:
            continue
        body = body_map[title]
        if limits is None:
            paras = blocks(body)
            require(len(paras) == 1, f"「{title}」须为一段连贯说明")
            items = [paras]
        else:
            items = numbered_items(body, title, *limits)
        require(items or not req, f"「{title}」内容不能为空")
        if items:
            disp = "为什么要重建" if kind == "breaker" else title
            revisions.append(RevisionBlock(kind, disp, items))
    return track, revisions


def read_review(path: Path) -> Review:
    text = path.read_text(encoding="utf-8-sig")

    for pattern, err_msg in FORBIDDEN_LEAKS:
        require(not re.search(pattern, text), err_msg)

    match = re.search(r"^# 《(.+?)》影谱剧本评估\s*$", text, re.M)
    require(match, "一级标题格式应为 # 《片名》影谱剧本评估")
    project_title = match[1].strip()

    sections = re.split(r"^## ([一二三四五]、[^\n]+)\n", text, flags=re.M)[1:]
    titles, parts = sections[::2], sections[1::2]
    require(len(parts) == 5, "报告须严格包含五节（一至五）")
    require(
        titles[0] == "一、总览与结论"
        and titles[1] in ("二、分项评分表", "二、十维评分表")
        and titles[2] == "三、剧本定位与核心优劣势"
        and titles[3] in ("四、深度诊断", "四、十维深度诊断"),
        "前四节标题须依次为：一、总览与结论；二、分项评分表；三、剧本定位与核心优劣势；四、深度诊断",
    )
    require(
        titles[4] in ("五、修改方案", "五、重建前置门槛"),
        "第五节标题须为「五、修改方案」（常规轨）或「五、重建前置门槛」（重建轨）",
    )

    sec1 = parts[0]
    first_sub = re.search(r"^###[ \t]+", sec1, re.M)
    require(first_sub, "第一节须包含「### 整体评价」和「### 评估结论」")
    meta_chunk = sec1[:first_sub.start()]
    fields = dict(re.findall(r"^\s*-\s*\*\*([^*\n]+)\*\*[：:\s]*([^\n]+)", meta_chunk, re.M))
    required_keys = ("稿件阶段", "类型与美学口径", "阅读范围", "Logline", "综合评级")
    require(all(k in fields and fields[k].strip() for k in required_keys),
            f"第一节缺少必填字段：{'、'.join(required_keys)}")
    sub1 = named_blocks(sec1[first_sub.start():])
    require([t for t, _ in sub1] == ["整体评价", "评估结论"],
            "第一节小节须依次为「### 整体评价」与「### 评估结论」")
    overall_eval = " ".join(blocks(sub1[0][1]))
    verdict = " ".join(blocks(sub1[1][1]))
    require(overall_eval and verdict, "「整体评价」与「评估结论」均不能为空")

    sec2 = parts[1]
    explicit = re.search(r"^\*\*总分\s*(?:(\d+)\s*[/／]\s*100|待定)\*\*\s*$", sec2, re.M)
    require(explicit, "第二节须标明 **总分 NN / 100** 或 **总分待定**")
    declared_total = int(explicit[1]) if explicit[1] else None

    mark = r"(\d+(?:\.\d+)?%?|\—|-|待定|待评)"
    rows = re.findall(
        rf"^\|\s*([^|\n]+?)\s*\|\s*{mark}\s*\|\s*{mark}\s*\|\s*{mark}\s*\|\s*([^|\n]+?)\s*\|",
        sec2, re.M,
    )
    data_rows = [r for r in rows if clean(r[0]) not in ("评估维度", "维度", "合计", "总计")]
    require(
        [clean(r[0]) for r in data_rows] == list(map(clean, DIMS)),
        "分项评分表须严格按规范顺序填写全部 10 个评估维度（含第 10 项「电影化叙事」）",
    )

    scores: list[int | None] = []
    judgments: list[str] = []
    for idx, (dim_name, w_str, s_str, ws_str, judge) in enumerate(data_rows):
        exp_w = WEIGHTS[idx]
        w_num = re.sub(r"%$", "", w_str.strip())
        require(w_num.isdigit() and int(w_num) == exp_w,
                f"维度「{DIMS[idx]}」权重须为 {exp_w}%")
        if s_str.isdigit():
            sc = int(s_str)
            require(0 <= sc <= DIM_MAX, f"维度「{DIMS[idx]}」得分须为 0–10 的整数")
            exp_ws = (Decimal(sc) * Decimal(exp_w) / Decimal(10)).quantize(Decimal("0.1"))
            try:
                got_ws = Decimal(ws_str.strip()).quantize(Decimal("0.1"))
            except Exception as exc:
                raise ValueError(f"维度「{DIMS[idx]}」加权分格式错误：{ws_str}") from exc
            require(got_ws == exp_ws,
                    f"维度「{DIMS[idx]}」加权分应为 {exp_ws}（当前为 {ws_str}）")
            scores.append(sc)
        else:
            require(s_str in ("待评", "待定", "—", "-"), f"维度「{DIMS[idx]}」得分无效：{s_str}")
            scores.append(None)
        j_text = judge.strip()
        require(len(j_text) >= 12, f"维度「{DIMS[idx]}」核心判断过短，须交代长处与扣分项")
        judgments.append(j_text)

    weighted, exact_sum, calc_total = compute_weighted(scores)
    require(
        declared_total == calc_total,
        f"申报总分（{declared_total}）与各项加权汇总（{exact_sum} → {calc_total}）不一致",
    )

    score_grade, _ = compute_grade(scores, calc_total, "A")
    track, revisions = parse_revisions(
        titles[4], parts[4], require_p0=score_grade in ("B 档", "C 档"),
    )
    if score_grade == "D 档":
        require(track == "B", "D 档须使用「五、重建前置门槛」，取消 P0/P1/P2 局部修改")
    if any(block.kind == "p0" for block in revisions):
        require(any(score is not None and score <= 7 for score in scores),
                "存在 P0 核心必改时，对应维度须低于 8/10；无核心问题请省略 P0")

    if track == "B":
        require(calc_total is None or calc_total <= 47,
                f"重建轨（Track B）加权总分须 ≤ 47/100（当前为 {calc_total}）")
        require(all(score is None or score <= 4 for score in (scores[1], scores[4])),
                "重建轨（Track B）的「结构与因果」与「人物与核心关系」已评分项均须 ≤ 4/10，证据不足可待评")
        require(bool(re.search(r"\*\*[^*\n]+\*\*", verdict)),
                "重建轨（Track B）的「评估结论」须用 **...** 包裹后半句定性结论，以便自动标红加粗")

    exp_grade, exp_tagline = compute_grade(scores, calc_total, track)
    raw_grade = fields["综合评级"].strip()
    parts_grade = re.split(r"[｜|]", raw_grade, maxsplit=1)
    got_grade = re.sub(r"\s+", " ", parts_grade[0].strip())
    if re.fullmatch(r"[SABCD]档", got_grade):
        got_grade = f"{got_grade[0]} 档"
    require(
        got_grade == exp_grade,
        f"综合评级与分数及核心项门槛不符：按规则应为「{exp_grade}」（{exp_tagline}），当前写为「{got_grade}」",
    )
    grade_tagline = parts_grade[1].strip() if len(parts_grade) > 1 and parts_grade[1].strip() else exp_tagline

    sub3 = named_blocks(parts[2])
    require(len(sub3) == 3, "第三节须包含「剧本定位」「核心优势/可留创意种子」「核心劣势/核心失灵症结」三个小节")
    pos_head_raw, pos_body = sub3[0]
    m_pos = re.match(r"^剧本定位[：:]\s*(.+)$", pos_head_raw)
    require(m_pos, "第三节首小节标题格式须为「### 剧本定位：<完整主标题>」")
    positioning = parse_positioning(m_pos[1], pos_body)

    pros_title, pros_body = sub3[1]
    cons_title, cons_body = sub3[2]
    if track == "B":
        require(pros_title in ("可留创意种子", "核心优势"), "重建轨第三节第二小节应为「可留创意种子」")
        require(cons_title in ("核心失灵症结", "核心劣势"), "重建轨第三节第三小节应为「核心失灵症结」")
        pros_items = numbered_items(pros_body, pros_title, 0, 2)
        cons_items = numbered_items(cons_body, cons_title, 2, 3)
    else:
        require(pros_title == "核心优势" and cons_title == "核心劣势",
                "常规轨第三节后两小节须依次为「核心优势」和「核心劣势」")
        pros_items = numbered_items(pros_body, pros_title, 2, 3)
        cons_items = numbered_items(cons_body, cons_title, 2, 3)

    sub4 = named_blocks(parts[3])
    require(len(sub4) == 10, "第四节「深度诊断」必须严格包含 10 个独立维度小节")
    diagnosis: list[DimDetail] = []
    for idx, ((h_title, h_body), dim_name) in enumerate(zip(sub4, DIMS, strict=True), 1):
        valid_titles = {
            clean(f"{idx:02d} {dim_name}"),
            clean(f"{idx}. {dim_name}"),
            clean(f"{idx} {dim_name}"),
            clean(dim_name),
        }
        require(clean(h_title) in valid_titles,
                f"第四节第 {idx} 项标题应为「### {idx:02d} {dim_name}」（当前为「{h_title}」）")
        diagnosis.append(parse_dim_detail(f"{idx:02d} {dim_name}", h_body))

    return Review(
        title=project_title,
        fields={k: v.strip() for k, v in fields.items() if k != "综合评级"},
        grade_code=exp_grade,
        grade_tagline=grade_tagline,
        overall_eval=overall_eval,
        verdict=verdict,
        total=calc_total,
        exact_sum=exact_sum,
        scores=scores,
        weighted=weighted,
        judgments=judgments,
        positioning=positioning,
        pros_title=pros_title,
        pros_items=pros_items,
        cons_title=cons_title,
        cons_items=cons_items,
        diagnosis=diagnosis,
        track=track,
        revisions=revisions,
    )


def make_style(face=REG, size=10.5, leading=16.8, color=BODY):
    return ParagraphStyle(
        "Yingpu",
        fontName=face,
        fontSize=size,
        leading=leading,
        textColor=HexColor(color),
        wordWrap="CJK",
        allowWidows=0,
        allowOrphans=0,
    )


def para(text: str, fmt=None, *, body_wrap=True, bold_color=None):
    pieces = re.split(r"\*\*(.+?)\*\*", text, flags=re.S)
    chunks = []
    for index, part in enumerate(pieces):
        esc = escape(part)
        if index % 2 == 0:
            chunks.append(esc)
        elif bold_color:
            chunks.append(f'<font color="{bold_color}"><b>{esc}</b></font>')
        else:
            chunks.append(f"<b>{esc}</b>")
    marked = "".join(chunks)
    cls = ChineseBodyParagraph if body_wrap else Paragraph
    return cls(marked, fmt or make_style())


def draw_label(canvas, text, x, y, face=MED, size=11, color=INK, align="left"):
    canvas.setFont(face, size)
    canvas.setFillColor(HexColor(color))
    fn = {"left": canvas.drawString, "right": canvas.drawRightString, "center": canvas.drawCentredString}[align]
    fn(x, H - y, text)


def hline(canvas, y, color=RULE, width=0.55):
    canvas.setLineWidth(width)
    canvas.setStrokeColor(HexColor(color))
    canvas.line(L, H - y, R, H - y)


def masthead(canvas, title, page):
    canvas.setFillColor(HexColor(PAPER))
    canvas.rect(0, 0, W, H, fill=1, stroke=0)
    with Image.open(ASSETS / "logo.png") as image:
        height = 20
        width = height * image.width / image.height
        canvas.drawImage(ImageReader(image.copy()), R - width, H - 30 - height, width, height, mask="auto")
    draw_label(canvas, "影谱剧本评估", L, 40, BOLD, 12.2, INK)
    draw_label(canvas, f"《{title}》", L, 55, REG, 8.6, MUTED)
    hline(canvas, 68)
    canvas.setStrokeColor(HexColor(BRIGHT_TEAL))
    canvas.setLineWidth(1.7)
    canvas.line(L, H - 68, L + 30, H - 68)
    hline(canvas, 792)
    draw_label(canvas, "影谱剧本评估", L, 810, REG, 8.8, MUTED)
    draw_label(canvas, f"{page:02d}", R, 810, BOLD, 9.0, BLUE, align="right")


def overview_masthead(canvas, title, page):
    canvas.setFillColor(HexColor(PAPER))
    canvas.rect(0, 0, W, H, fill=1, stroke=0)
    with Image.open(ASSETS / "logo.png") as image:
        height = 23
        width = height * image.width / image.height
        canvas.drawImage(ImageReader(image.copy()), L, H - 26 - height, width, height, mask="auto")
    sep = L + width + 9
    canvas.setStrokeColor(HexColor(RULE))
    canvas.setLineWidth(0.6)
    canvas.line(sep, H - 28, sep, H - 48)
    draw_label(canvas, "影谱剧本评估", sep + 11, 41, BOLD, 10.2, INK)
    draw_label(canvas, f"《{title}》", R, 41, BOLD, 10.0, INK, align="right")
    hline(canvas, 63)
    for start, end, color in ((L, L + 24, BRIGHT_BLUE), (L + 25, L + 37, BRIGHT_TEAL)):
        canvas.setLineWidth(2)
        canvas.setStrokeColor(HexColor(color))
        canvas.line(start, H - 63, end, H - 63)
    hline(canvas, 792)
    draw_label(canvas, "影谱 AI · 评估结果仅供参考", L, 810, REG, 8.8, MUTED)
    draw_label(canvas, f"{page:02d}", R, 810, BOLD, 9.0, BLUE, align="right")


def polygon_path(canvas, vertices):
    p = canvas.beginPath()
    p.moveTo(vertices[0][0], H - vertices[0][1])
    for x, y in vertices[1:]:
        p.lineTo(x, H - y)
    p.close()
    return p


def draw_option1_radar(canvas, scores, cy, radius):
    """Draw Option 1 Unified 10-point Radar Chart with 6.0 amber benchmark ring & anti-clipping labels."""
    cx = W / 2

    def pt(index, scale):
        angle = index * tau / 10
        return cx + radius * scale * sin(angle), cy - radius * scale * cos(angle)

    edge = [pt(i, 1.0) for i in range(10)]

    for j in range(1, 6):
        s = j / 5.0
        if j == 3:
            canvas.saveState()
            canvas.setStrokeColor(HexColor(BENCH_AMBER))
            canvas.setLineWidth(1.25)
            canvas.setDash(4, 3)
            canvas.drawPath(polygon_path(canvas, [pt(i, s) for i in range(10)]), stroke=1, fill=0)
            canvas.restoreState()
        else:
            canvas.setStrokeColor(HexColor("#9AB9DB" if j == 5 else "#D7E5F3"))
            canvas.setLineWidth(0.82 if j == 5 else 0.52)
            canvas.drawPath(polygon_path(canvas, [pt(i, s) for i in range(10)]), stroke=1, fill=0)

    canvas.setStrokeColor(HexColor("#B7CDE4"))
    canvas.setLineWidth(0.52)
    for x, y in edge:
        canvas.line(cx, H - cy, x, H - y)

    verts = [pt(i, s / DIM_MAX) for i, s in enumerate(scores) if s is not None]
    canvas.saveState()
    if len(verts) == len(DIMS):
        outline = polygon_path(canvas, verts)
        canvas.setFillColor(HexColor("#68A7E7"))
        canvas.setFillAlpha(0.19)
        canvas.drawPath(outline, fill=1, stroke=0)
        canvas.setStrokeColor(HexColor("#59A4EE"))
        for w, op in ((14, 0.045), (8.5, 0.09), (4.5, 0.24)):
            canvas.setLineWidth(w)
            canvas.setStrokeAlpha(op)
            canvas.drawPath(outline, stroke=1, fill=0)
        canvas.setStrokeAlpha(1)
        canvas.setStrokeColor(HexColor(BLUE))
        canvas.setLineWidth(1.55)
        canvas.drawPath(outline, stroke=1, fill=0)
    for x, y in verts:
        canvas.setFillColor(HexColor("#5296DC"))
        canvas.setFillAlpha(0.20)
        canvas.circle(x, H - y, 6.0, stroke=0, fill=1)
        canvas.setFillAlpha(1)
        canvas.setFillColor(HexColor("#F8FCFF"))
        canvas.setStrokeColor(HexColor(BRIGHT_BLUE))
        canvas.setLineWidth(1.05)
        canvas.circle(x, H - y, 2.8, stroke=1, fill=1)
    canvas.restoreState()

    canvas.saveState()
    for j in (2, 3, 4, 5):
        s = j / 5.0
        x0, y0 = pt(0, s)
        x1, y1 = pt(1, s)
        tx, ty = (x0 + x1) / 2, (y0 + y1) / 2
        lbl = str(j * 2)
        font = BOLD if j == 3 else REG
        tw = pdfmetrics.stringWidth(lbl, font, 7.5)
        canvas.setFillColor(HexColor(PAPER))
        canvas.roundRect(tx - tw / 2 - 2.2, H - ty - 4.4, tw + 4.4, 8.8, 2, fill=1, stroke=0)
        canvas.setFont(font, 7.5)
        canvas.setFillColor(HexColor(BENCH_AMBER if j == 3 else "#8BA3BC"))
        canvas.drawCentredString(tx, H - ty - 2.4, lbl)
    canvas.restoreState()

    x1, y1 = pt(1, 0.60)
    x2, y2 = pt(2, 0.60)
    bx, by = (x1 + x2) / 2, (y1 + y2) / 2
    tag = "6.0 基准线"
    tw = pdfmetrics.stringWidth(tag, BOLD, 7.5)
    canvas.saveState()
    canvas.setFillColor(HexColor(BENCH_BG))
    canvas.setStrokeColor(HexColor(BENCH_BORDER))
    canvas.setLineWidth(0.7)
    canvas.roundRect(bx + 6, H - by - 6.5, tw + 9, 13, 3.2, fill=1, stroke=1)
    canvas.setFont(BOLD, 7.5)
    canvas.setFillColor(HexColor(BENCH_TEXT))
    canvas.drawString(bx + 10.5, H - by - 2.6, tag)
    canvas.restoreState()

    for i, ((_, y), (name, weight, is_pillar), score) in enumerate(zip(edge, DIMS_SPEC, scores, strict=True)):
        if i == 0:
            x, y_name, align = cx, y - 33, "center"
        elif i == 5:
            x, y_name, align = cx, y + 18, "center"
        else:
            x = (cx + radius + 16) if i < 5 else (cx - radius - 16)
            align = "left" if i < 5 else "right"
            y_name = y - 6

        draw_label(canvas, name, x, y_name, BOLD, 9.2, INK, align)
        main_s = "待评" if score is None else f"{score}/10"
        sub_s = f" · 权重{weight}%"
        mw = pdfmetrics.stringWidth(main_s, BOLD, 10.8)
        sw = pdfmetrics.stringWidth(sub_s, REG, 8.0)
        total_w = mw + sw
        if align == "center":
            sx = x - total_w / 2
        elif align == "right":
            sx = x - total_w
        else:
            sx = x
        draw_label(canvas, main_s, sx, y_name + 15.2, BOLD, 10.8, BLUE, "left")
        draw_label(canvas, sub_s, sx + mw, y_name + 14.8, REG, 8.0, BLUE if is_pillar else MUTED, "left")


def score_bar(canvas, x, y, width, score, maximum, color):
    canvas.setFillColor(HexColor("#CBE0EC"))
    canvas.roundRect(x, H - y - 4, width, 4, 2, fill=1, stroke=0)
    if score:
        canvas.setFillColor(HexColor(color))
        canvas.roundRect(x, H - y - 4, max(4, width * score / maximum), 4, 2, fill=1, stroke=0)


def block_micro_summary(review: Review) -> str:
    parts = []
    for _, short_name, idxs, max_w in BLOCKS_SPEC:
        ws = [review.weighted[i] for i in idxs]
        if all(v is not None for v in ws):
            s = sum(ws, Decimal("0.0"))
            parts.append(f"{short_name} {fmt_dec(s)}/{max_w}")
        else:
            parts.append(f"{short_name} 待评")
    return " · ".join(parts)


def score_page(review: Review, path: Path) -> None:
    canvas = Canvas(str(path), pagesize=A4, pageCompression=1, pdfVersion=(1, 4))
    overview_masthead(canvas, review.title, 1)

    draw_label(canvas, "综合评估", L, 114, BOLD, 30, INK)
    stage = para(review.fields["稿件阶段"], make_style(REG, 9.8, 13, MUTED))
    _, st_h = stage.wrap(WIDTH, 26)
    stage.drawOn(canvas, L, H - 126 - st_h)

    card_top = 152
    card_h = 92
    canvas.setFillColor(HexColor("#EDF7F8"))
    canvas.setStrokeColor(HexColor("#CBE3E7"))
    canvas.setLineWidth(0.7)
    canvas.roundRect(L, H - card_top - card_h, WIDTH, card_h, 8, fill=1, stroke=1)

    split_x = L + WIDTH * 0.40
    canvas.setStrokeColor(HexColor("#C7DCE2"))
    canvas.setLineWidth(0.6)
    canvas.line(split_x, H - (card_top + 14), split_x, H - (card_top + card_h - 14))

    draw_label(canvas, "综合得分", L + 18, card_top + 22, BOLD, 10.8, TEAL)
    num_str = "待定" if review.total is None else str(review.total)
    num_size = 26 if review.total is None else 38
    draw_label(canvas, num_str, L + 17, card_top + 61, BOLD, num_size, TEAL)
    offset = pdfmetrics.stringWidth(num_str, BOLD, num_size) + 8
    if review.total is not None:
        draw_label(canvas, "/ 100", L + 17 + offset, card_top + 59, REG, 11.5, MUTED)
    draw_label(canvas, "分项加权汇总", L + 18, card_top + 74, REG, 8.2, MUTED)
    score_bar(canvas, L + 18, card_top + 80, (split_x - L) - 36, review.total, 100, BRIGHT_TEAL)

    rx = split_x + 18
    draw_label(canvas, "综合评级", rx, card_top + 22, BOLD, 10.8, BLUE)
    pill_color = GRADE_COLORS.get(review.grade_code, BLUE)
    pill_w = max(48, pdfmetrics.stringWidth(review.grade_code, BOLD, 11.2) + 20)
    canvas.setFillColor(HexColor(pill_color))
    canvas.roundRect(rx, H - (card_top + 55), pill_w, 21, 5, fill=1, stroke=0)
    canvas.setFont(BOLD, 11.2)
    canvas.setFillColor(HexColor(PAPER))
    canvas.drawCentredString(rx + pill_w / 2, H - (card_top + 48.2), review.grade_code)

    tag_x = rx + pill_w + 10
    tag_w = R - tag_x - 12
    tag_para = para(review.grade_tagline, make_style(BOLD, 10.4, 13.5, INK))
    _, th = tag_para.wrap(tag_w, 28)
    tag_para.drawOn(canvas, tag_x, H - (card_top + 44.5) - th / 2)

    micro = block_micro_summary(review)
    draw_label(canvas, micro, rx, card_top + 78, REG, 7.6, MUTED)

    is_alert = (review.track == "B")
    v_top = card_top + card_h + 14
    verdict_para = para(
        review.verdict,
        make_style(REG, 9.9, 15.0, "#2B3A4A" if is_alert else BODY),
        body_wrap=True,
        bold_color=ALERT_RED if is_alert else None,
    )
    _, v_text_h = verdict_para.wrap(WIDTH - 78, 140)
    require(v_text_h <= 76, "第 01 页「评估结论」文字过长，请控制在 95 字以内")
    v_card_h = max(84, v_text_h + 44)

    canvas.setFillColor(HexColor(ALERT_BG if is_alert else "#F3F7FD"))
    canvas.setStrokeColor(HexColor(ALERT_BORDER if is_alert else "#D6E6F8"))
    canvas.setLineWidth(0.8)
    canvas.roundRect(L, H - v_top - v_card_h, WIDTH, v_card_h, 8, fill=1, stroke=1)

    if is_alert:
        canvas.setFillColor(HexColor(ALERT_RED))
        canvas.roundRect(L, H - v_top - v_card_h, 4.2, v_card_h, 2, fill=1, stroke=0)

    icx = L + 34
    icy = v_top + v_card_h / 2
    canvas.setFillColor(HexColor("#F9DED9" if is_alert else "#E0EDF9"))
    canvas.circle(icx, H - icy, 17, fill=1, stroke=0)
    if is_alert:
        canvas.setFont(BOLD, 16)
        canvas.setFillColor(HexColor(ALERT_RED))
        canvas.drawCentredString(icx, H - icy - 5.5, "!")
    else:
        canvas.setStrokeColor(HexColor(BLUE))
        canvas.setLineWidth(1.45)
        for idx_l, lw in enumerate((13, 13, 8.5)):
            ly = icy - 5.5 + 5.5 * idx_l
            canvas.line(icx - 6, H - ly, icx - 6 + lw, H - ly)

    draw_label(canvas, "评估结论", L + 62, v_top + 24, BOLD, 13.5, ALERT_RED if is_alert else INK)
    if is_alert:
        badge = "结构预警"
        bw = pdfmetrics.stringWidth(badge, BOLD, 8.0) + 12
        canvas.setFillColor(HexColor(ALERT_RED))
        canvas.roundRect(L + 126, H - (v_top + 25.5), bw, 14, 3.5, fill=1, stroke=0)
        canvas.setFont(BOLD, 8.0)
        canvas.setFillColor(HexColor(PAPER))
        canvas.drawCentredString(L + 126 + bw / 2, H - (v_top + 21.2), badge)

    verdict_para.drawOn(canvas, L + 62, H - (v_top + 32) - v_text_h)

    r_head_y = v_top + v_card_h + 26
    draw_label(canvas, "分项评分", L, r_head_y, BOLD, 18.5, INK)
    draw_label(canvas, "统一 10 分制 · 虚线为 6.0 基准线", R, r_head_y - 1, REG, 8.8, MUTED, align="right")

    radar_cy = (r_head_y + 772) / 2 + 2
    radar_radius = min(110, (772 - r_head_y - 96) / 2)
    draw_option1_radar(canvas, review.scores, radar_cy, radar_radius)

    canvas.showPage()
    canvas.save()


class Bookmark(Flowable):
    def __init__(self, key, title):
        super().__init__()
        self.key, self.title = key, title

    def draw(self):
        self.canv.bookmarkPage(self.key)
        self.canv.addOutlineEntry(self.title, self.key)


def section_heading(title, key, size=20, space_after=12):
    return [
        CondPageBreak(110),
        Bookmark(key, title),
        para(title, make_style(BOLD, size, size + 6, INK), body_wrap=False),
        Spacer(1, space_after),
    ]


def card_panel(items, *, split_in_row=False, fill=PANEL, accent=None, accent_width=2.6,
               pad_x=16, pad_top=13, pad_bottom=12, border_color=RULE):
    tbl = Table([[items]], colWidths=[WIDTH], splitInRow=int(split_in_row))
    cmds = [
        ("BACKGROUND", (0, 0), (-1, -1), HexColor(fill)),
        ("BOX", (0, 0), (-1, -1), 0.55, HexColor(border_color)),
        ("LEFTPADDING", (0, 0), (-1, -1), pad_x),
        ("RIGHTPADDING", (0, 0), (-1, -1), pad_x),
        ("TOPPADDING", (0, 0), (-1, -1), pad_top),
        ("BOTTOMPADDING", (0, 0), (-1, -1), pad_bottom),
    ]
    if accent:
        cmds.append(("LINEBEFORE", (0, 0), (0, -1), accent_width, HexColor(accent)))
    tbl.setStyle(TableStyle(cmds))
    return tbl


class PriorityHeading(Flowable):
    def __init__(self, badge="P0", label="核心必改", color=BLUE):
        super().__init__()
        self.badge, self.label, self.color = badge, label, color
        self.height = 20

    def draw(self):
        self.canv.setFillColor(HexColor(self.color))
        self.canv.roundRect(0, 1, 30, 18, 8, fill=1, stroke=0)
        self.canv.setFillColor(HexColor(PAPER))
        self.canv.setFont(BOLD, 9.8)
        self.canv.drawCentredString(15, 6.2, self.badge)
        self.canv.setFillColor(HexColor(self.color))
        self.canv.setFont(BOLD, 13.2)
        self.canv.drawString(38, 4.6, self.label)


def build_block_table(review: Review, block_title: str, idxs: tuple[int, ...], max_weight: int) -> Table:
    ws = [review.weighted[i] for i in idxs]
    if all(v is not None for v in ws):
        blk_sum = f"{fmt_dec(sum(ws, Decimal('0.0')))} / {max_weight}"
    else:
        blk_sum = f"待评 / {max_weight}"

    hdr_row = Table(
        [[
            para(block_title, make_style(BOLD, 12.2, 16, INK), body_wrap=False),
            Paragraph(
                f'<para align="right"><font color="{BLUE}"><b>{escape(blk_sum)}</b></font></para>',
                make_style(BOLD, 11.4, 16, BLUE),
            ),
        ]],
        colWidths=[WIDTH - 130, 102],
    )
    hdr_row.setStyle(TableStyle([
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 0),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
    ]))

    rows = [[hdr_row]]
    for dim_idx in idxs:
        dim_name, weight, is_pillar = DIMS_SPEC[dim_idx]
        score = review.scores[dim_idx]
        detail = review.diagnosis[dim_idx]
        score_str = "待评" if score is None else f"{score} / 10"
        weight_color = BLUE if is_pillar else MUTED

        dim_hdr = Table(
            [[
                para(f"{dim_idx + 1:02d} {dim_name}", make_style(BOLD, 10.8, 15, BLUE), body_wrap=False),
                Paragraph(
                    f'<para align="right"><font color="{BLUE}"><b>{escape(score_str)}</b></font>'
                    f'<font size="8.4" color="{weight_color}">　·　权重 {weight}%</font></para>',
                    make_style(BOLD, 10.4, 15, BLUE),
                ),
            ]],
            colWidths=[WIDTH - 178, 150],
        )
        dim_hdr.setStyle(TableStyle([
            ("LEFTPADDING", (0, 0), (-1, -1), 0),
            ("RIGHTPADDING", (0, 0), (-1, -1), 0),
            ("TOPPADDING", (0, 0), (-1, -1), 0),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ]))

        cell_flow = [
            dim_hdr,
            Spacer(1, 5),
            para(f"**综述：**{detail.overview}", make_style(REG, 9.8, 15.6, BODY), body_wrap=True),
        ]
        for head, body in detail.issues:
            cell_flow.append(Spacer(1, 4))
            bullet_html = (
                f'<font color="{BLUE}">●</font> '
                f'<font color="{INK}"><b>{escape(head)}：</b></font>'
                f'{escape(body)}'
            )
            cell_flow.append(ChineseBodyParagraph(bullet_html, make_style(REG, 9.4, 14.8, BODY)))
        rows.append([cell_flow])

    tbl = Table(rows, colWidths=[WIDTH], repeatRows=0)
    cmds = [
        ("BACKGROUND", (0, 0), (-1, 0), HexColor("#E6EFFA")),
        ("BACKGROUND", (0, 1), (-1, -1), HexColor(PANEL_SOFT)),
        ("BOX", (0, 0), (-1, -1), 0.65, HexColor("#CEE0F2")),
        ("LINEBEFORE", (0, 0), (0, 0), 3.0, HexColor(BLUE)),
        ("LINEBELOW", (0, 0), (-1, -2), 0.55, HexColor("#D8E6F4")),
        ("LEFTPADDING", (0, 0), (-1, -1), 14),
        ("RIGHTPADDING", (0, 0), (-1, -1), 14),
        ("TOPPADDING", (0, 0), (-1, 0), 9),
        ("BOTTOMPADDING", (0, 0), (-1, 0), 9),
        ("TOPPADDING", (0, 1), (-1, -1), 10),
        ("BOTTOMPADDING", (0, 1), (-1, -1), 10),
    ]
    tbl.setStyle(TableStyle(cmds))
    return tbl


def revision_card(block: RevisionBlock):
    styles = {
        "overall": ("#F3F7FD", "#7D9FCD", BLUE, 2.2),
        "p0": (PANEL, BLUE, BLUE, 3.2),
        "p1": ("#F3F7FD", "#7D9FCD", BLUE, 1.8),
        "p2": ("#F7FAFD", "#BDCEE3", MUTED, 1.0),
        "breaker": (ALERT_BG, ALERT_RED, ALERT_RED, 3.2),
        "seed": (LIGHT_TEAL, TEAL, TEAL, 2.0),
        "gate": (PANEL, BLUE, BLUE, 2.6),
    }
    fill, accent, title_color, weight = styles[block.kind]
    if block.kind == "p0":
        title_flow = PriorityHeading("P0", "核心必改", BLUE)
    elif block.kind == "p1":
        title_flow = PriorityHeading("P1", "重点提升", "#2B6CB0")
    elif block.kind == "p2":
        title_flow = PriorityHeading("P2", "局部打磨", "#5A728A")
    else:
        title_flow = para(block.title, make_style(BOLD, 12.8, 18, title_color), body_wrap=False)

    flow = [title_flow]
    for paragraphs in block.items:
        flow.extend([Spacer(1, 7), para(paragraphs[0], make_style(REG, 9.8, 15.6, BODY), body_wrap=True)])
        for p in paragraphs[1:]:
            flow.extend([Spacer(1, 5), para(p, make_style(REG, 9.8, 15.6, BODY), body_wrap=True)])
    card = card_panel(
        flow, split_in_row=True, fill=fill, accent=accent, accent_width=weight,
        pad_x=15, pad_top=11, pad_bottom=11,
        border_color=ALERT_BORDER if block.kind == "breaker" else RULE,
    )
    first_h = flow[2].wrap(WIDTH - 34, H)[1]
    return card, 56 + min(first_h, 68)


def revision_title(track: str) -> str:
    return "重建前置门槛" if track == "B" else "修改方案"


def render_body(review: Review, path: Path) -> None:
    document = BaseDocTemplate(
        str(path), pagesize=A4, pageCompression=1,
        title=f"《{review.title}》影谱剧本评估",
    )
    frame_height = H - 144
    frame = Frame(L, 62, WIDTH, frame_height, leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0)

    def draw_page(canvas, doc):
        masthead(canvas, review.title, doc.page + 1)

    document.addPageTemplates(PageTemplate(id="Interior", frames=frame, onPage=draw_page))
    flow = []

    # ---- PAGE 02: 稿件信息与评分明细 ----
    flow.extend(section_heading("稿件信息与评分明细", "scores", size=19, space_after=8))
    field_items = [("名称", f"《{review.title}》")] + [
        (k, review.fields[k]) for k in ("稿件阶段", "类型与美学口径", "阅读范围", "Logline")
    ]
    fields_tbl = Table(
        [[para(k, make_style(BOLD, 8.8, 12.6, TEAL), body_wrap=False),
          para(v, make_style(REG, 8.8, 12.6, BODY), body_wrap=True)]
         for k, v in field_items],
        colWidths=[88, WIDTH - 88],
    )
    fields_tbl.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), HexColor("#F3F7FD")),
        ("BOX", (0, 0), (-1, -1), 0.5, HexColor(RULE)),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING", (0, 0), (-1, -1), 2.8),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 2.8),
        ("LEFTPADDING", (0, 0), (-1, -1), 8),
        ("RIGHTPADDING", (0, 0), (-1, -1), 8),
    ]))
    flow.extend([fields_tbl, Spacer(1, 9)])

    col_widths = [106, 42, 34, 42, WIDTH - 224]
    cells = [[
        para(col, make_style(BOLD, 8.8, 12.5, PAPER), body_wrap=False)
        for col in ("评估维度", "权重", "得分", "加权分", "核心判断")
    ]]
    for (name, weight, is_pillar), score, ws, judge in zip(
        DIMS_SPEC, review.scores, review.weighted, review.judgments, strict=True
    ):
        cells.append([
            para(name, make_style(BOLD if is_pillar else REG, 8.7, 12.2, INK), body_wrap=False),
            para(f"{weight}%", make_style(BOLD if is_pillar else REG, 8.6, 12.2, BLUE if is_pillar else MUTED), body_wrap=False),
            para("待评" if score is None else str(score), make_style(BOLD, 9.2, 12.2, BLUE), body_wrap=False),
            para("—" if ws is None else fmt_dec(ws), make_style(REG, 8.6, 12.2, BODY), body_wrap=False),
            para(judge, make_style(REG, 8.4, 11.9, BODY), body_wrap=True),
        ])

    if review.total is not None and review.exact_sum is not None:
        if review.exact_sum == Decimal(review.total):
            sum_note = f"综合总分 {review.total} / 100 · {review.grade_code}（{review.grade_tagline}）"
        else:
            sum_note = f"精确加权和 {fmt_dec(review.exact_sum)}，四舍五入取整 {review.total} / 100 · {review.grade_code}"
        sum_ws = fmt_dec(review.exact_sum)
    else:
        sum_ws = "待定"
        sum_note = f"存在待评维度 · {review.grade_code}（{review.grade_tagline}）"

    cells.append([
        para("合计", make_style(BOLD, 8.9, 12.5, INK), body_wrap=False),
        para("100%", make_style(BOLD, 8.6, 12.5, INK), body_wrap=False),
        para("—", make_style(REG, 8.6, 12.5, MUTED), body_wrap=False),
        para(sum_ws, make_style(BOLD, 9.0, 12.5, TEAL), body_wrap=False),
        para(sum_note, make_style(BOLD, 8.5, 12.2, TEAL), body_wrap=True),
    ])

    grid = Table(cells, colWidths=col_widths, repeatRows=1)
    grid.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), HexColor("#246884")),
        ("ROWBACKGROUNDS", (0, 1), (-1, -2), [HexColor(PAPER), HexColor("#F2F7FC")]),
        ("BACKGROUND", (0, -1), (-1, -1), HexColor("#E9F4F6")),
        ("LINEBELOW", (0, 0), (-1, -2), 0.35, HexColor(RULE)),
        ("LINEABOVE", (0, -1), (-1, -1), 0.8, HexColor("#A8CED4")),
        ("BOX", (0, 0), (-1, -1), 0.5, HexColor(RULE)),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 4.2),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4.2),
        ("LEFTPADDING", (0, 0), (-1, -1), 6.0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6.0),
    ]))
    flow.extend([grid, PageBreak()])

    # ---- PAGE 03+: 剧本定位 + 核心优势与核心劣势 ----
    flow.extend(section_heading("剧本定位", "positioning", size=19, space_after=10))
    pos = review.positioning

    pos_banner = card_panel(
        [para(pos.headline, make_style(BOLD, 12.4, 18, INK), body_wrap=True)],
        fill="#EEF5FD", accent=BLUE, accent_width=3.2, pad_x=14, pad_top=9, pad_bottom=9,
    )
    flow.extend([pos_banner, Spacer(1, 10)])
    for p in pos.opening:
        flow.extend([para(p, make_style(REG, 10.2, 16.5, BODY), body_wrap=True), Spacer(1, 8)])

    ruler_rows = []
    for k, v in pos.rulers:
        ruler_rows.append([
            para(k, make_style(BOLD, 9.8, 15.2, BLUE), body_wrap=False),
            para(v, make_style(REG, 9.8, 15.2, BODY), body_wrap=True),
        ])
    ruler_tbl = Table(ruler_rows, colWidths=[66, WIDTH - 66])
    ruler_tbl.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), HexColor(PANEL_SOFT)),
        ("BOX", (0, 0), (-1, -1), 0.55, HexColor("#D4E3F3")),
        ("LINEBEFORE", (0, 0), (0, -1), 2.5, HexColor(BRIGHT_TEAL)),
        ("LINEBELOW", (0, 0), (-1, -2), 0.4, HexColor("#DCE8F4")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING", (0, 0), (-1, -1), 7),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
        ("LEFTPADDING", (0, 0), (-1, -1), 11),
        ("RIGHTPADDING", (0, 0), (-1, -1), 11),
    ]))
    flow.extend([ruler_tbl, Spacer(1, 10)])

    for p in pos.closing:
        flow.extend([para(p, make_style(REG, 10.2, 16.5, BODY), body_wrap=True), Spacer(1, 8)])
    flow.append(Spacer(1, 8))

    pc_heading = "创意种子与失灵症结" if review.track == "B" else "核心优势与核心劣势"
    pros_flow = [para(review.pros_title, make_style(BOLD, 12.2, 17, TEAL), body_wrap=False)]
    for item_paras in review.pros_items:
        pros_flow.extend([Spacer(1, 6), para(item_paras[0], make_style(REG, 9.8, 15.4, BODY), body_wrap=True)])
        for p in item_paras[1:]:
            pros_flow.extend([Spacer(1, 4), para(p, make_style(REG, 9.8, 15.4, BODY), body_wrap=True)])
    pros_card = card_panel(
        pros_flow, split_in_row=True, fill=LIGHT_TEAL, accent=TEAL, accent_width=2.8,
        pad_x=15, pad_top=11, pad_bottom=11, border_color="#C6E4E7",
    )

    cons_flow = [para(review.cons_title, make_style(BOLD, 12.2, 17, ALERT_RED), body_wrap=False)]
    for item_paras in review.cons_items:
        cons_flow.extend([Spacer(1, 6), para(item_paras[0], make_style(REG, 9.8, 15.4, BODY), body_wrap=True)])
        for p in item_paras[1:]:
            cons_flow.extend([Spacer(1, 4), para(p, make_style(REG, 9.8, 15.4, BODY), body_wrap=True)])
    cons_card = card_panel(
        cons_flow, split_in_row=True, fill="#FDF6F4", accent=ALERT_RED, accent_width=2.8,
        pad_x=15, pad_top=11, pad_bottom=11, border_color=ALERT_BORDER,
    )

    pros_h = pros_card.wrap(WIDTH, H)[1]
    cons_h = cons_card.wrap(WIDTH, H)[1]
    flow.extend([
        CondPageBreak(min(pros_h + 52, 220)),
        Bookmark("pros_cons", pc_heading),
        para(pc_heading, make_style(BOLD, 19, 25, INK), body_wrap=False),
        Spacer(1, 10),
        pros_card,
        Spacer(1, 10),
        CondPageBreak(min(cons_h + 12, 180)),
        cons_card,
        Spacer(1, 18),
    ])

    # ---- SECTION 4: 深度诊断 ----
    for blk_i, (blk_title, _, idxs, max_w) in enumerate(BLOCKS_SPEC):
        blk_tbl = build_block_table(review, blk_title, idxs, max_w)
        blk_h = blk_tbl.wrap(WIDTH, H)[1]
        needed = (blk_h + 10) if blk_h <= 460 else 220
        if blk_i == 0:
            flow.extend([
                CondPageBreak(min(needed + 42, 260)),
                Bookmark("details", "深度诊断"),
                para("深度诊断", make_style(BOLD, 19, 25, INK), body_wrap=False),
                Spacer(1, 10),
            ])
        else:
            flow.append(CondPageBreak(needed))
        flow.extend([blk_tbl, Spacer(1, 12)])

    flow.append(Spacer(1, 6))

    # ---- SECTION 5: 修改方案 / 重建前置门槛 ----
    rev_title = revision_title(review.track)
    for idx_r, block in enumerate(review.revisions):
        card, start_h = revision_card(block)
        card_h = card.wrap(WIDTH, H)[1]
        keep_need = (card_h + 8) if card_h <= 260 else start_h
        if idx_r == 0:
            flow.extend([
                CondPageBreak(min(keep_need + 42, 260)),
                Bookmark("revisions", rev_title),
                para(rev_title, make_style(BOLD, 19, 25, INK), body_wrap=False),
                Spacer(1, 10),
            ])
        else:
            flow.append(CondPageBreak(keep_need))
        flow.extend([card, Spacer(1, 10)])

    document.build(flow)


def run(source: Path, out: Path, manifest: Path | None = None) -> dict:
    source = source.expanduser().resolve()
    out = out.expanduser().resolve()
    manifest = (manifest or out.with_suffix(".manifest.json")).expanduser().resolve()
    require(source.is_file() and source.suffix.lower() == ".md", "需要可读的 .md 源文件")
    require(out.suffix.lower() == ".pdf", "输出路径的扩展名须为 .pdf")
    require(manifest.suffix.lower() == ".json", "清单路径的扩展名须为 .json")
    require(not out.exists() and not manifest.exists(), "PDF 或交付清单已存在，请使用新路径以保留历史版本")
    review = read_review(source)
    for face, filename in (
        (REG, "YingpuSans-Regular.ttf"),
        (MED, "YingpuSans-Bold.ttf"),
        (BOLD, "YingpuSans-Bold.ttf"),
    ):
        if face not in pdfmetrics.getRegisteredFontNames():
            pdfmetrics.registerFont(TTFont(face, str(ASSETS / "fonts" / filename)))
    pdfmetrics.registerFontFamily(REG, normal=REG, bold=BOLD, italic=REG, boldItalic=BOLD)

    out.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".yingpu-", dir=out.parent) as tmp:
        root = Path(tmp)
        cover, score_p, body, staged = (root / n for n in ("cover.pdf", "score.pdf", "body.pdf", "result.pdf"))
        render_cover(
            review.title,
            review.total,
            review.grade_code,
            review.grade_tagline,
            review.overall_eval,
            cover,
        )
        score_page(review, score_p)
        render_body(review, body)

        writer = PdfWriter()
        writer.append(cover, import_outline=False)
        writer.append(score_p, import_outline=False)
        reader = PdfReader(body)
        writer.append(reader, import_outline=False)
        writer.add_outline_item("封面", 0)
        writer.add_outline_item("综合评估与分项评分", 1)
        for item in reader.outline:
            writer.add_outline_item(item.title, 2 + reader.get_destination_page_number(item))
        writer.add_metadata({"/Title": f"《{review.title}》影谱剧本评估", "/Author": "影谱"})
        writer.write(staged)

        final = PdfReader(staged)
        page_texts = [p.extract_text() for p in final.pages[1:]]
        actual = "".join(clean(t) for t in page_texts)

        expected = [
            review.verdict,
            *review.fields.values(),
            *review.judgments,
            review.positioning.headline,
            *review.positioning.opening,
            *(v for _, v in review.positioning.rulers),
            *review.positioning.closing,
            review.pros_title,
            review.cons_title,
            *(part for item in review.pros_items for part in item),
            *(part for item in review.cons_items for part in item),
            "深度诊断",
            *(blk[0] for blk in BLOCKS_SPEC),
            *(d.overview for d in review.diagnosis),
            *(body for d in review.diagnosis for _, body in d.issues),
            revision_title(review.track),
            *(b.title for b in review.revisions),
            *(part for b in review.revisions for item in b.items for part in item),
        ]
        missing = [part for part in expected if clean(part) not in actual]
        if missing:
            raise ValueError(f"PDF 文字与 Markdown 核对未通过，缺失片段示例：{missing[0][:30]}")

        for page_num, text in enumerate(page_texts, 1):
            require(re.search(rf"(?<!\d){page_num:02d}(?=\n|$)", text),
                    f"第 {page_num} 页页脚页码校验失败")

        files = [{"path": str(source)}, {"path": str(out)}]
        # Both machine-readable outputs are serialized by Python, never authored
        # as JSON by the model. Exclusive creation preserves earlier reports.
        payload = json.dumps({"version": 1, "files": files}, ensure_ascii=False, allow_nan=False)
        manifest.parent.mkdir(parents=True, exist_ok=True)
        with out.open("xb") as stream:
            stream.write(staged.read_bytes())
        try:
            with manifest.open("x", encoding="utf-8") as stream:
                stream.write(payload)
        except OSError:
            out.unlink()
            raise

    return {
        "status": "succeeded", "path": str(out), "pages": len(final.pages),
        "total_score": review.total, "grade": review.grade_code, "track": review.track,
        "manifest_path": str(manifest), "files": files,
    }


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("-o", "--output", type=Path)
    parser.add_argument("--manifest", type=Path, help="新的文件交付清单路径，默认与 PDF 同名 .manifest.json")
    options = parser.parse_args()
    out = options.output or options.source.with_suffix(".pdf")
    if options.source.suffix.lower() != ".md" or out.suffix.lower() != ".pdf":
        parser.error("输入需要 .md，输出需要 .pdf")
    try:
        summary = run(options.source, out, options.manifest)
    except (ValueError, OSError) as error:
        parser.exit(1, f"{error}\n")
    print(json.dumps(summary, ensure_ascii=False, allow_nan=False))


if __name__ == "__main__":
    main()
