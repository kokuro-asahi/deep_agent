"""影谱人物评估报告与矢量关系图。"""
from __future__ import annotations

from contextlib import redirect_stdout
import html
import json
import math
import random
import re
import sys
from pathlib import Path
from typing import Any

from pypdf import PdfReader
from validate_report import validate
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_JUSTIFY, TA_LEFT, TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas as rl_canvas
from reportlab.platypus import (
    BaseDocTemplate,
    Flowable,
    Frame,
    NextPageTemplate,
    PageBreak,
    PageTemplate,
    Paragraph,
    Spacer,
    Table,
    TableStyle,
    KeepTogether,
)

PAGE_W, PAGE_H = A4  # 595.27 x 841.89 pt

# ── 视觉色板 ──
C_COVER_BG = colors.HexColor("#D9D8D3")
C_PAGE_BG = colors.HexColor("#FCFBF8")
C_INK_DARK = colors.HexColor("#1F1F1D")
C_INK_BODY = colors.HexColor("#363531")
C_INK_MUTED = colors.HexColor("#6E6C65")
C_RULE = colors.HexColor("#BBB9B1")
C_CALLOUT_BG = colors.HexColor("#EEEDE7")
C_CALLOUT_BAR = colors.HexColor("#383833")

C_NAVY = colors.HexColor("#162E49")
C_BLUE = colors.HexColor("#175AC1")
C_TEAL = colors.HexColor("#00796F")
C_NODE_BORDER = colors.HexColor("#9EAFC3")
C_LINE_MAIN = colors.HexColor("#8DB1DE")
C_LINE_OTHER = colors.HexColor("#89C6BE")
C_TAG_MAIN_BG = colors.HexColor("#EEF5FF")
C_TAG_OTHER_BG = colors.HexColor("#EAF7F4")
C_SPOTLIGHT_BG = colors.HexColor("#F0F6FD")
C_TBL_BORDER = colors.HexColor("#D6E4EE")
C_TBL_ALT = colors.HexColor("#F5F8FC")
C_SCORE_HIGH = colors.HexColor("#175AC1")
C_SCORE_MID = colors.HexColor("#00796F")
C_SCORE_LOW = colors.HexColor("#B83B2A")

SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_ROOT = SCRIPT_DIR.parent
ASSETS_DIR = SKILL_ROOT / "assets"
FONTS_DIR = Path("/usr/local/share/fonts/deepagent")


def register_fonts() -> tuple[str, str]:
    reg_path = FONTS_DIR / "NotoSansSC-Regular.ttf"
    bold_path = FONTS_DIR / "NotoSansSC-Bold.ttf"
    if not reg_path.exists() or not bold_path.exists():
        raise FileNotFoundError(f"缺少全字库中文字体：{FONTS_DIR}")
    if "YP-Regular" not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont("YP-Regular", str(reg_path)))
    if "YP-Bold" not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont("YP-Bold", str(bold_path)))
    pdfmetrics.registerFontFamily(
        "YP-Sans",
        normal="YP-Regular",
        bold="YP-Bold",
        italic="YP-Regular",
        boldItalic="YP-Bold",
    )
    return "YP-Regular", "YP-Bold"


# ── Markdown 文本内联转换 ──
def md_inline_to_rl(text: str) -> str:
    """将 Markdown 行内加粗、斜体、反引号安全转为 ReportLab Paragraph XML。"""
    s = html.escape(text.strip())
    # **bold**
    s = re.sub(r"\*\*(.+?)\*\*", r'<font name="YP-Bold" color="#1F1F1D">\1</font>', s)
    # `code`
    s = re.sub(r"`(.+?)`", r'<font name="YP-Bold" color="#162E49">\1</font>', s)
    return s


# ── 自定义 Flowables ──
class SectionBanner(Flowable):
    """章节大开篇：左眉标 + 大号加粗主体名 + 右上角单色同心涟漪人物徽章。"""

    def __init__(
        self,
        eyebrow: str,
        title: str,
        bookmark_key: str = "",
        bookmark_label: str = "",
        show_badge: bool = True,
    ):
        super().__init__()
        self.eyebrow = eyebrow
        self.title = title
        self.bookmark_key = bookmark_key
        self.bookmark_label = bookmark_label or f"{eyebrow} · {title}" if eyebrow else title
        self.show_badge = show_badge
        self.width = PAGE_W - 76
        self.height = 54 if show_badge else 40

    def draw(self) -> None:
        c = self.canv
        if self.bookmark_key:
            c.bookmarkPage(self.bookmark_key)
            c.addOutlineEntry(self.bookmark_label, self.bookmark_key, level=0, closed=False)

        c.saveState()
        # 左侧小眉标
        if self.eyebrow:
            c.setFont("YP-Regular", 9.2)
            c.setFillColor(C_INK_MUTED)
            c.drawString(0, self.height - 12, self.eyebrow)

        # 左侧大标题（自动根据长度微调字号避免撞右侧徽章）
        max_w = self.width - (115 if self.show_badge else 10)
        font_sz = 21
        while font_sz > 14 and pdfmetrics.stringWidth(self.title, "YP-Bold", font_sz) > max_w:
            font_sz -= 1
        c.setFont("YP-Bold", font_sz)
        c.setFillColor(C_INK_DARK)
        title_y = self.height - 38 if self.eyebrow else self.height - 26
        c.drawString(0, title_y, self.title)

        # 右侧迷你涟漪人物剪影徽章（300 DPI 超清原版徽章）
        badge_path = ASSETS_DIR / "inner_ripple_badge.png"
        if self.show_badge and badge_path.exists():
            bw, bh = 96.0, 52.8
            c.drawImage(
                str(badge_path),
                self.width - bw,
                0.5,
                width=bw,
                height=bh,
                preserveAspectRatio=True,
            )
        c.restoreState()


class ScoreStripFlowable(Flowable):
    """单人档案顶部的五格四维得分胶囊条（结构 / 观念 / 欲望 / 伦理 / 综合）。"""

    def __init__(self, scores: list[tuple[str, str]], width: float):
        super().__init__()
        self.scores = scores  # [(label, val_str), ...]
        self.width = width
        self.height = 29

    def _score_color(self, val_str: str) -> colors.Color:
        try:
            v = float(re.sub(r"[^\d.]", "", val_str))
        except Exception:
            return C_INK_MUTED
        if v >= 8.0:
            return C_SCORE_HIGH
        if v >= 6.5:
            return C_SCORE_MID
        return C_SCORE_LOW

    def draw(self) -> None:
        c = self.canv
        c.saveState()
        n = len(self.scores)
        if n == 0:
            c.restoreState()
            return
        gap = 7.0
        box_w = (self.width - gap * (n - 1)) / n
        box_h = 26.0
        for idx, (lbl, val) in enumerate(self.scores):
            x = idx * (box_w + gap)
            is_total = ("综合" in lbl) or (idx == n - 1 and n >= 5)
            if is_total:
                c.setFillColor(C_NAVY)
                c.roundRect(x, 1.5, box_w, box_h, 5, stroke=0, fill=1)
                c.setFont("YP-Regular", 7.6)
                c.setFillColor(colors.HexColor("#B8CBE0"))
                c.drawString(x + 9, 10.5, lbl)
                c.setFont("YP-Bold", 12.0)
                c.setFillColor(colors.white)
                c.drawRightString(x + box_w - 9, 9.5, val)
            else:
                c.setFillColor(colors.white)
                c.setStrokeColor(C_TBL_BORDER)
                c.setLineWidth(0.8)
                c.roundRect(x, 1.5, box_w, box_h, 5, stroke=1, fill=1)
                c.setFont("YP-Regular", 7.6)
                c.setFillColor(C_INK_MUTED)
                c.drawString(x + 8, 10.5, lbl)
                col = self._score_color(val)
                c.setFont("YP-Bold", 11.0)
                c.setFillColor(col)
                c.drawRightString(x + box_w - 8, 9.5, val)
                # 底部迷你进度细条
                try:
                    ratio = max(0.0, min(1.0, float(re.sub(r"[^\d.]", "", val)) / 10.0))
                except Exception:
                    ratio = 0.0
                if ratio > 0:
                    c.setFillColor(colors.HexColor("#E8EEF5"))
                    c.rect(x + 8, 4.5, box_w - 16, 2.0, stroke=0, fill=1)
                    c.setFillColor(col)
                    c.rect(x + 8, 4.5, (box_w - 16) * ratio, 2.0, stroke=0, fill=1)
        c.restoreState()


class RefusalStrip(Flowable):
    """紧贴坐标卡下方的「他的“不肯”」一句式点睛栏（还原原书坐标卡最后一行）。"""

    def __init__(self, body_text: str, width: float):
        super().__init__()
        self.width = width
        self.pad_x = 11
        self.pad_y = 6.5
        style = ParagraphStyle(
            "RefusalBody",
            fontName="YP-Regular",
            fontSize=8.8,
            leading=14.0,
            textColor=C_INK_DARK,
            alignment=TA_LEFT,
            wordWrap="CJK",
        )
        markup = f'<font name="YP-Bold" color="#162E49">他的“不肯”：</font>{md_inline_to_rl(body_text)}'
        self.para = Paragraph(markup, style)
        _, h = self.para.wrap(self.width - self.pad_x * 2 - 4, 300)
        self.height = h + self.pad_y * 2

    def draw(self) -> None:
        c = self.canv
        c.saveState()
        c.setFillColor(C_CALLOUT_BG)
        c.roundRect(0, 0, self.width, self.height, 3, stroke=0, fill=1)
        c.setFillColor(C_NAVY)
        c.rect(0, 0, 2.6, self.height, stroke=0, fill=1)
        self.para.drawOn(c, self.pad_x + 2, self.pad_y)
        c.restoreState()


class RevisionCallout(Flowable):
    """浅蓝底 + 左侧蓝色粗竖线的「整体修改意见」专属行动卡片。"""

    def __init__(self, body_text: str, width: float, title: str = "整体修改意见"):
        super().__init__()
        self.width = width
        self.title = title
        self.pad_x = 12
        self.pad_y = 7.5
        style = ParagraphStyle(
            "RevBody",
            fontName="YP-Regular",
            fontSize=8.8,
            leading=13.8,
            textColor=C_INK_BODY,
            alignment=TA_LEFT,
            wordWrap="CJK",
        )
        self.para = Paragraph(md_inline_to_rl(body_text), style)
        _, h = self.para.wrap(self.width - self.pad_x * 2 - 4, 800)
        self.height = h + self.pad_y * 2 + 15

    def draw(self) -> None:
        c = self.canv
        c.saveState()
        c.setFillColor(C_SPOTLIGHT_BG)
        c.roundRect(0, 0, self.width, self.height, 4, stroke=0, fill=1)
        c.setFillColor(C_BLUE)
        c.rect(0, 0, 3.0, self.height, stroke=0, fill=1)
        c.setFont("YP-Bold", 9.0)
        c.setFillColor(C_BLUE)
        c.drawString(self.pad_x + 2, self.height - 14.5, self.title)
        self.para.drawOn(c, self.pad_x + 2, self.pad_y)
        c.restoreState()


class VerdictCallout(Flowable):
    """暖灰浅底 + 左侧 2.4pt 深炭竖线的核心结论提要框。"""

    def __init__(self, text: str, width: float):
        super().__init__()
        self.width = width
        self.pad_x = 14
        self.pad_y = 8.5
        style = ParagraphStyle(
            "VerdictBody",
            fontName="YP-Bold",
            fontSize=9.8,
            leading=15.6,
            textColor=C_INK_DARK,
            alignment=TA_LEFT,
            wordWrap="CJK",
        )
        self.para = Paragraph(md_inline_to_rl(text), style)
        _, h = self.para.wrap(self.width - self.pad_x * 2 - 4, 1000)
        self.height = h + self.pad_y * 2

    def draw(self) -> None:
        c = self.canv
        c.saveState()
        c.setFillColor(C_CALLOUT_BG)
        c.rect(0, 0, self.width, self.height, stroke=0, fill=1)
        c.setFillColor(C_CALLOUT_BAR)
        c.rect(0, 0, 2.6, self.height, stroke=0, fill=1)
        self.para.drawOn(c, self.pad_x + 2, self.pad_y)
        c.restoreState()


class SubHeadingFlowable(Flowable):
    """三级小标题（带左侧细蓝条点缀，自动避开孤立在页底）。"""

    def __init__(self, title: str, width: float, bookmark_key: str = ""):
        super().__init__()
        self.title = title
        self.width = width
        self.bookmark_key = bookmark_key
        self.height = 22
        self.keepWithNext = True

    def draw(self) -> None:
        c = self.canv
        if self.bookmark_key:
            c.bookmarkPage(self.bookmark_key)
            c.addOutlineEntry(self.title, self.bookmark_key, level=1, closed=False)
        c.saveState()
        c.setFillColor(C_NAVY)
        c.roundRect(0, 6.5, 3.0, 11.5, 1.2, stroke=0, fill=1)
        c.setFont("YP-Bold", 11.0)
        c.setFillColor(C_NAVY)
        c.drawString(9, 7.8, self.title)
        c.restoreState()


# ── 人物关系图专页绘制 ──
def _seg_intersect(a: tuple[float, float], b: tuple[float, float], c: tuple[float, float], d: tuple[float, float]) -> bool:
    """判断两线段 ab 与 cd 是否在内部严格相交（共用端点不算交叉）。"""
    if a == c or a == d or b == c or b == d:
        return False
    def ccw(p1: tuple[float, float], p2: tuple[float, float], p3: tuple[float, float]) -> float:
        return (p3[1] - p1[1]) * (p2[0] - p1[0]) - (p2[1] - p1[1]) * (p3[0] - p1[0])
    d1, d2 = ccw(a, c, d), ccw(b, c, d)
    d3, d4 = ccw(a, b, c), ccw(a, b, d)
    return ((d1 > 0 and d2 < 0) or (d1 < 0 and d2 > 0)) and ((d3 > 0 and d4 < 0) or (d3 < 0 and d4 > 0))


def _pt_seg_dist(p: tuple[float, float], a: tuple[float, float], b: tuple[float, float]) -> float:
    px, py = p
    ax, ay = a
    bx, by = b
    dx, dy = bx - ax, by - ay
    l2 = dx * dx + dy * dy
    if l2 < 1e-9:
        return math.hypot(px - ax, py - ay)
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / l2))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def _rect_edge_point(cx: float, cy: float, half_w: float, half_h: float, tx: float, ty: float) -> tuple[float, float]:
    """求从节点中心 (cx, cy) 射向目标 (tx, ty) 的射线与节点矩形边界的交点。"""
    dx, dy = tx - cx, ty - cy
    if abs(dx) < 1e-6 and abs(dy) < 1e-6:
        return cx, cy
    sx = half_w / abs(dx) if abs(dx) > 1e-6 else 1e9
    sy = half_h / abs(dy) if abs(dy) > 1e-6 else 1e9
    s = min(sx, sy)
    return cx + dx * s, cy + dy * s


def compute_layered_layout(
    people: list[dict[str, str]],
    links: list[dict[str, str]],
    center: str,
    x_min: float,
    x_max: float,
    y_min: float,
    y_max: float,
) -> dict[str, tuple[float, float]]:
    """
    零穿心、零交叉优先的通用人物关系拓扑排版引擎（适配 2~14 位人物）：
      1. 根据人数生成疏朗的分层网格槽位（主角居中，外围留足双行胶囊走廊）；
      2. 通过多起点 2-opt 局部最优搜索动态交换人物槽位，最小化：
         - 连线穿过第三方节点卡片（致命惩罚，彻底消灭穿心线）
         - 两条连线交叉（重度惩罚，优先求解平面无交叉布局）
         - 跨层长连线（把有关系的阵营自动聚成邻居）
         - 边与节点近距离擦边（保证胶囊有充足呼吸空间）
    """
    others = [p["name"] for p in people if p["name"] != center]
    n_other = len(others)
    W = x_max - x_min
    H = y_max - y_min
    cx = (x_min + x_max) / 2.0
    cy = (y_min + y_max) / 2.0

    if n_other == 0:
        return {center: (cx, cy)}

    # 按人数构造疏朗的分层网格槽位（ReportLab 坐标：y_max 在上，y_min 在下）
    if n_other <= 4:
        center_pos = (cx, cy)
        all_slots = [
            (x_min + W * 0.12, y_max - H * 0.12),
            (x_max - W * 0.12, y_max - H * 0.12),
            (x_min + W * 0.12, y_min + H * 0.12),
            (x_max - W * 0.12, y_min + H * 0.12),
        ]
    elif n_other <= 6:
        center_pos = (cx, y_min + H * 0.52)
        all_slots = [
            (x_min + W * 0.18, y_max - H * 0.08),
            (x_max - W * 0.18, y_max - H * 0.08),
            (x_min + W * 0.04, y_min + H * 0.52),
            (x_max - W * 0.04, y_min + H * 0.52),
            (x_min + W * 0.18, y_min + H * 0.08),
            (x_max - W * 0.18, y_min + H * 0.08),
        ]
    elif n_other <= 8:
        center_pos = (cx, y_min + H * 0.52)
        all_slots = [
            (x_min + W * 0.06, y_max - H * 0.07),
            (cx, y_max - H * 0.07),
            (x_max - W * 0.06, y_max - H * 0.07),
            (x_min + W * 0.03, y_min + H * 0.52),
            (x_max - W * 0.03, y_min + H * 0.52),
            (x_min + W * 0.06, y_min + H * 0.07),
            (cx, y_min + H * 0.07),
            (x_max - W * 0.06, y_min + H * 0.07),
        ]
    elif n_other <= 11:
        # 经典 4 层 12 槽网格（顶3 / 主角行左右2 / 中下3 / 底3）
        center_pos = (cx, y_min + H * 0.62)
        all_slots = [
            (x_min + W * 0.06, y_max - H * 0.06),
            (cx, y_max - H * 0.06),
            (x_max - W * 0.06, y_max - H * 0.06),
            (x_min + W * 0.02, y_min + H * 0.62),
            (x_max - W * 0.02, y_min + H * 0.62),
            (x_min + W * 0.06, y_min + H * 0.32),
            (cx, y_min + H * 0.32),
            (x_max - W * 0.06, y_min + H * 0.32),
            (x_min + W * 0.06, y_min + H * 0.05),
            (cx, y_min + H * 0.05),
            (x_max - W * 0.06, y_min + H * 0.05),
        ]
    else:
        # 12~13 个其他人物（最多 14 人）：4 层 14 槽
        center_pos = (cx, y_min + H * 0.62)
        all_slots = [
            (x_min + W * 0.04, y_max - H * 0.05),
            (x_min + W * 0.35, y_max - H * 0.05),
            (x_max - W * 0.35, y_max - H * 0.05),
            (x_max - W * 0.04, y_max - H * 0.05),
            (x_min + W * 0.02, y_min + H * 0.62),
            (x_max - W * 0.02, y_min + H * 0.62),
            (x_min + W * 0.05, y_min + H * 0.32),
            (cx, y_min + H * 0.32),
            (x_max - W * 0.05, y_min + H * 0.32),
            (x_min + W * 0.04, y_min + H * 0.05),
            (x_min + W * 0.35, y_min + H * 0.05),
            (x_max - W * 0.35, y_min + H * 0.05),
            (x_max - W * 0.04, y_min + H * 0.05),
        ]

    # 如果人数略少于槽位数，保留最对称的槽位子集（通过虚拟空节点参与 2-opt，自动选最优空位！）
    padded_names = list(others) + [f"__EMPTY_{k}__" for k in range(len(all_slots) - n_other)]
    valid_edges = [(lk["source"], lk["target"]) for lk in links if lk["source"] != lk["target"]]
    main_adj = {lk["target"] if lk["source"] == center else lk["source"] for lk in links if lk["source"] == center or lk["target"] == center}

    # 预计算每对槽位距离，加速 2-opt
    slot_center_dist = [math.hypot(sx - center_pos[0], sy - center_pos[1]) for sx, sy in all_slots]

    def eval_cost(perm: list[str]) -> float:
        pos: dict[str, tuple[float, float]] = {center: center_pos}
        for nm, sl in zip(perm, all_slots):
            if not nm.startswith("__EMPTY_"):
                pos[nm] = sl
        cost = 0.0
        # 1. 穿心线检测（第三方节点离线段 < 50pt 施加致命惩罚）
        for u, v in valid_edges:
            if u not in pos or v not in pos:
                continue
            pu, pv = pos[u], pos[v]
            for w, pw in pos.items():
                if w == u or w == v:
                    continue
                d = _pt_seg_dist(pw, pu, pv)
                if d < 52.0:
                    cost += 15000.0 + (52.0 - d) * 300.0
                elif d < 72.0:
                    cost += (72.0 - d) * 18.0
        # 2. 边交叉检测
        for i in range(len(valid_edges)):
            u1, v1 = valid_edges[i]
            if u1 not in pos or v1 not in pos:
                continue
            for j in range(i + 1, len(valid_edges)):
                u2, v2 = valid_edges[j]
                if u2 not in pos or v2 not in pos:
                    continue
                if _seg_intersect(pos[u1], pos[v1], pos[u2], pos[v2]):
                    cost += 4000.0
        # 3. 边长与阵营紧凑度（把有连线的人物拉成邻居，避免长对角线）
        for u, v in valid_edges:
            if u not in pos or v not in pos:
                continue
            pu, pv = pos[u], pos[v]
            dist = math.hypot(pu[0] - pv[0], pu[1] - pv[1])
            cost += dist * 1.1
            if dist > W * 0.56:
                cost += (dist - W * 0.56) * 5.0
        # 4. 非主角直连的外围人物尽量放外圈，主角直连的优先放近圈
        for idx, nm in enumerate(perm):
            if nm.startswith("__EMPTY_"):
                continue
            if nm not in main_adj:
                cost -= slot_center_dist[idx] * 0.25
        return cost

    rng = random.Random(2026)
    best_perm = list(padded_names)
    best_cost = eval_cost(best_perm)

    restarts = 45 if len(padded_names) <= 12 else 30
    for _ in range(restarts):
        cur = list(padded_names)
        rng.shuffle(cur)
        cur_cost = eval_cost(cur)
        improved = True
        while improved:
            improved = False
            for i in range(len(cur)):
                for j in range(i + 1, len(cur)):
                    cur[i], cur[j] = cur[j], cur[i]
                    nc = eval_cost(cur)
                    if nc < cur_cost - 1e-6:
                        cur_cost = nc
                        improved = True
                    else:
                        cur[i], cur[j] = cur[j], cur[i]
        if cur_cost < best_cost:
            best_perm, best_cost = list(cur), cur_cost

    final_pos: dict[str, tuple[float, float]] = {center: center_pos}
    for nm, sl in zip(best_perm, all_slots):
        if not nm.startswith("__EMPTY_"):
            final_pos[nm] = sl
    return final_pos


class NetworkPageFlowable(Flowable):
    """整页矢量人物关系图。"""

    def __init__(
        self,
        net_data: dict[str, Any],
        script_title: str,
        draft_label: str,
        bookmark_key: str = "sec_network",
    ):
        super().__init__()
        self.net = net_data
        self.script_title = script_title
        self.draft_label = draft_label
        self.bookmark_key = bookmark_key
        # 占满内容区（使用独立无常规页眉的 NetworkPageTemplate）
        self.width = PAGE_W - 72
        self.height = PAGE_H - 96

    def _trunc(self, text: str, font: str, size: float, max_w: float) -> str:
        if pdfmetrics.stringWidth(text, font, size) <= max_w:
            return text
        t = text
        while len(t) > 1 and pdfmetrics.stringWidth(t + "…", font, size) > max_w:
            t = t[:-1]
        return t + "…"

    def draw(self) -> None:
        c = self.canv
        c.bookmarkPage(self.bookmark_key)
        c.addOutlineEntry("人物关系图", self.bookmark_key, level=0, closed=False)

        c.saveState()
        W = self.width
        H = self.height
        people = self.net["people"]
        links = self.net["links"]
        center = self.net["center"]
        spotlight = self.net.get("spotlight")

        # 1. 顶部轻量栏
        top_y = H - 8
        c.setFont("YP-Bold", 10.5)
        c.setFillColor(C_NAVY)
        c.drawString(0, top_y, "影谱人物评估")
        # 蓝青短装饰条
        c.setFillColor(C_TEAL)
        c.rect(0, top_y - 9, 34, 2.2, stroke=0, fill=1)
        c.setFillColor(C_TBL_BORDER)
        c.rect(34, top_y - 8.5, W - 34, 0.8, stroke=0, fill=1)

        c.setFont("YP-Regular", 9.5)
        c.setFillColor(C_INK_MUTED)
        right_meta = f"《{self.script_title}》" + (f" / {self.draft_label}" if self.draft_label else "")
        c.drawRightString(W, top_y, right_meta)

        # 2. 主标题 + 统计 + 图例
        title_y = top_y - 42
        c.setFont("YP-Bold", 24)
        c.setFillColor(C_NAVY)
        c.drawString(0, title_y, "人物关系图")

        c.setFont("YP-Regular", 10.5)
        c.setFillColor(C_INK_BODY)
        c.drawRightString(W, title_y + 4, f"{len(people)} 位人物 / {len(links)} 组关系")

        sub_y = title_y - 22
        c.setFont("YP-Regular", 9.2)
        c.setFillColor(C_INK_MUTED)
        c.drawString(0, sub_y, "每条线的上方是戏剧关系，下方是剧本里的具体行动。")

        # 右侧双色图例
        short_center = re.sub(r"[（(].*?[）)]", "", center).strip() or center
        leg2 = "其他关系"
        leg1 = f"与{short_center}有关"
        c.setFont("YP-Bold", 8.8)
        w2 = pdfmetrics.stringWidth(leg2, "YP-Bold", 8.8)
        w1 = pdfmetrics.stringWidth(leg1, "YP-Bold", 8.8)
        x_leg2 = W - w2
        c.setFillColor(C_TEAL)
        c.circle(x_leg2 - 7, sub_y + 3, 2.6, stroke=0, fill=1)
        c.drawString(x_leg2, sub_y, leg2)

        x_leg1 = x_leg2 - 28 - w1
        c.setFillColor(C_BLUE)
        c.circle(x_leg1 - 7, sub_y + 3, 2.6, stroke=0, fill=1)
        c.drawString(x_leg1, sub_y, leg1)

        # 3. 底部高亮框区域预留
        spot_h = 0.0
        if spotlight and (spotlight.get("title") or spotlight.get("body")):
            spot_style = ParagraphStyle(
                "SpotBody",
                fontName="YP-Regular",
                fontSize=9.3,
                leading=15.0,
                textColor=C_INK_BODY,
                wordWrap="CJK",
            )
            body_para = Paragraph(md_inline_to_rl(spotlight.get("body", "")), spot_style)
            _, bh = body_para.wrap(W - 32, 200)
            spot_h = bh + 44
            # 画浅蓝圆角底框
            c.setFillColor(C_SPOTLIGHT_BG)
            c.roundRect(0, 8, W, spot_h, 8, stroke=0, fill=1)
            c.setFont("YP-Bold", 10.8)
            c.setFillColor(C_BLUE)
            c.drawString(16, 8 + spot_h - 22, spotlight.get("title", "关键场次说明"))
            body_para.drawOn(c, 16, 18)

        # 4. 关系图主画布区域
        graph_top = sub_y - 26
        graph_bot = (spot_h + 26) if spot_h > 0 else 22

        node_w = 82.0 if len(people) <= 11 else 76.0
        node_h = 40.0 if len(people) <= 11 else 36.0
        center_w = 94.0
        center_h = 44.0

        pos = compute_layered_layout(
            people,
            links,
            center,
            x_min=node_w / 2 + 4,
            x_max=W - node_w / 2 - 4,
            y_min=graph_bot + node_h / 2 + 4,
            y_max=graph_top - node_h / 2 - 4,
        )

        # 构建节点矩形表用于碰撞检测
        node_rects: dict[str, tuple[float, float, float, float]] = {}
        role_map = {p["name"]: p.get("role", "") for p in people}
        for p in people:
            nm = p["name"]
            x, y = pos[nm]
            w = center_w if nm == center else node_w
            h = center_h if nm == center else node_h
            node_rects[nm] = (x - w / 2, y - h / 2, x + w / 2, y + h / 2)

        # 5. 计算每条连线几何（若残余有第三方节点近距离阻挡，自动走平滑二次贝塞尔外弧绕开）
        edge_geoms: list[dict[str, Any]] = []
        for lk in links:
            s, t = lk["source"], lk["target"]
            if s not in pos or t not in pos:
                continue
            x1, y1 = pos[s]
            x2, y2 = pos[t]
            is_main = lk["category"] == "main" or s == center or t == center

            # 检测是否有第三方节点靠近直连线
            mx_line, my_line = (x1 + x2) / 2.0, (y1 + y2) / 2.0
            dx, dy = x2 - x1, y2 - y1
            length = math.hypot(dx, dy) or 1.0
            nx, ny = -dy / length, dx / length  # 单位法向量

            ctrl_pt = None
            min_clear = 999.0
            blocking_pt = None
            for nm, (ox, oy) in pos.items():
                if nm == s or nm == t:
                    continue
                d = _pt_seg_dist((ox, oy), (x1, y1), (x2, y2))
                if d < min_clear:
                    min_clear = d
                    blocking_pt = (ox, oy)

            if min_clear < 46.0 and blocking_pt is not None:
                # 朝远离阻挡节点的法向弯曲成平滑圆弧
                side = (blocking_pt[0] - mx_line) * nx + (blocking_pt[1] - my_line) * ny
                sgn = -1.0 if side >= 0 else 1.0
                bend = max(56.0, 90.0 - min_clear)
                ctrl_pt = (mx_line + sgn * nx * bend, my_line + sgn * ny * bend)

            # 计算卡片边界精确锚点
            sx0, sy0, sx1, sy1 = node_rects[s]
            tx0, ty0, tx1, ty1 = node_rects[t]
            aim_from_s = ctrl_pt if ctrl_pt else (x2, y2)
            aim_from_t = ctrl_pt if ctrl_pt else (x1, y1)
            p_start = _rect_edge_point(x1, y1, (sx1 - sx0) / 2.0, (sy1 - sy0) / 2.0, aim_from_s[0], aim_from_s[1])
            p_end = _rect_edge_point(x2, y2, (tx1 - tx0) / 2.0, (ty1 - ty0) / 2.0, aim_from_t[0], aim_from_t[1])

            # 画连线
            c.setStrokeColor(C_LINE_MAIN if is_main else C_LINE_OTHER)
            c.setLineWidth(1.45 if is_main else 1.15)
            if ctrl_pt:
                # 二次贝塞尔转三次控制点画在 ReportLab
                q1 = (p_start[0] + 2 / 3 * (ctrl_pt[0] - p_start[0]), p_start[1] + 2 / 3 * (ctrl_pt[1] - p_start[1]))
                q2 = (p_end[0] + 2 / 3 * (ctrl_pt[0] - p_end[0]), p_end[1] + 2 / 3 * (ctrl_pt[1] - p_end[1]))
                pth = c.beginPath()
                pth.moveTo(p_start[0], p_start[1])
                pth.curveTo(q1[0], q1[1], q2[0], q2[1], p_end[0], p_end[1])
                c.drawPath(pth, stroke=1, fill=0)
                # 曲线中点 t=0.5
                anchor_x = 0.25 * p_start[0] + 0.5 * ctrl_pt[0] + 0.25 * p_end[0]
                anchor_y = 0.25 * p_start[1] + 0.5 * ctrl_pt[1] + 0.25 * p_end[1]
            else:
                c.line(p_start[0], p_start[1], p_end[0], p_end[1])
                # 对于超长直连线（主角到最底行），标签略往外端 0.60 移入大留白走廊，避开中下行节点两侧
                frac = 0.50
                if length > 220:
                    frac = 0.60 if s == center else (0.40 if t == center else 0.50)
                anchor_x = p_start[0] + (p_end[0] - p_start[0]) * frac
                anchor_y = p_start[1] + (p_end[1] - p_start[1]) * frac

            # 端点小圆点锚点（增强视觉归属，一眼看出线条连着哪张卡片）
            c.setFillColor(C_BLUE if is_main else C_TEAL)
            c.circle(p_start[0], p_start[1], 2.1, stroke=0, fill=1)
            c.circle(p_end[0], p_end[1], 2.1, stroke=0, fill=1)

            edge_geoms.append({
                "lk": lk,
                "is_main": is_main,
                "ax": anchor_x,
                "ay": anchor_y,
                "p_start": p_start,
                "p_end": p_end,
            })

        # 6. 计算双行标签胶囊尺寸与初始位置（不硬截断 + 锚定己方线段 + 碰撞排斥）
        tag_items: list[dict[str, Any]] = []
        for eg in edge_geoms:
            lk = eg["lk"]
            rel_txt = lk["relation"] or "关联"
            act_txt = lk["action"] or (f"第 {lk['scenes']} 场" if lk.get("scenes") else "")

            rel_sz = 7.7
            while rel_sz > 6.3 and pdfmetrics.stringWidth(rel_txt, "YP-Bold", rel_sz) > 120:
                rel_sz -= 0.3
            act_sz = 6.8
            while act_sz > 5.7 and act_txt and pdfmetrics.stringWidth(act_txt, "YP-Regular", act_sz) > 124:
                act_sz -= 0.3

            w_rel = pdfmetrics.stringWidth(rel_txt, "YP-Bold", rel_sz)
            w_act = pdfmetrics.stringWidth(act_txt, "YP-Regular", act_sz) if act_txt else 0
            tw = max(w_rel, w_act) + 12
            th = 23.5 if act_txt else 14.5

            tag_items.append({
                "cx": eg["ax"],
                "cy": eg["ay"],
                "ox": eg["ax"],
                "oy": eg["ay"],
                "w": tw,
                "h": th,
                "rel": rel_txt,
                "act": act_txt,
                "rel_sz": rel_sz,
                "act_sz": act_sz,
                "is_main": eg["is_main"],
            })

        # 多轮碰撞排斥 + 轻弹簧拉回己方线段锚点（既绝对不重叠，又不乱飘离自己的线）
        pad_x, pad_y = 6.5, 5.0
        for _ in range(56):
            moved = False
            for a in tag_items:
                # 轻度拉回原锚点
                a["cx"] += (a["ox"] - a["cx"]) * 0.08
                a["cy"] += (a["oy"] - a["cy"]) * 0.08
            # 标签 vs 标签
            for i in range(len(tag_items)):
                a = tag_items[i]
                for j in range(i + 1, len(tag_items)):
                    b = tag_items[j]
                    ox = (a["w"] + b["w"]) / 2 + pad_x - abs(a["cx"] - b["cx"])
                    oy = (a["h"] + b["h"]) / 2 + pad_y - abs(a["cy"] - b["cy"])
                    if ox > 0 and oy > 0:
                        moved = True
                        if oy <= ox:
                            sgn = 1.0 if a["cy"] >= b["cy"] else -1.0
                            shift = oy / 2 + 0.8
                            a["cy"] += sgn * shift
                            b["cy"] -= sgn * shift
                        else:
                            sgn = 1.0 if a["cx"] >= b["cx"] else -1.0
                            shift = ox / 2 + 0.8
                            a["cx"] += sgn * shift
                            b["cx"] -= sgn * shift
            # 标签 vs 节点卡片
            for a in tag_items:
                for nm, (rx0, ry0, rx1, ry1) in node_rects.items():
                    rcx, rcy = (rx0 + rx1) / 2, (ry0 + ry1) / 2
                    rw, rh = rx1 - rx0, ry1 - ry0
                    ox = (a["w"] + rw) / 2 + 6.5 - abs(a["cx"] - rcx)
                    oy = (a["h"] + rh) / 2 + 5.5 - abs(a["cy"] - rcy)
                    if ox > 0 and oy > 0:
                        moved = True
                        if oy <= ox * 1.15:
                            a["cy"] += (oy + 1.2) if a["cy"] >= rcy else -(oy + 1.2)
                        else:
                            a["cx"] += (ox + 1.2) if a["cx"] >= rcx else -(ox + 1.2)
                a["cx"] = max(a["w"] / 2 + 2, min(W - a["w"] / 2 - 2, a["cx"]))
                a["cy"] = max(graph_bot + a["h"] / 2 + 2, min(graph_top - a["h"] / 2 - 2, a["cy"]))
            if not moved:
                break

        # 7. 绘制双行标签胶囊（加同色细腻边框；若被迫偏离锚点较远则画极细虚线指回己方连线）
        for tg in tag_items:
            dist_from_anchor = math.hypot(tg["cx"] - tg["ox"], tg["cy"] - tg["oy"])
            if dist_from_anchor > 20.0:
                c.saveState()
                c.setStrokeColor(C_LINE_MAIN if tg["is_main"] else C_LINE_OTHER)
                c.setLineWidth(0.75)
                c.setDash(2, 2)
                c.line(tg["ox"], tg["oy"], tg["cx"], tg["cy"])
                c.setFillColor(C_BLUE if tg["is_main"] else C_TEAL)
                c.circle(tg["ox"], tg["oy"], 1.8, stroke=0, fill=1)
                c.restoreState()

            tx = tg["cx"] - tg["w"] / 2
            ty = tg["cy"] - tg["h"] / 2
            c.setFillColor(C_TAG_MAIN_BG if tg["is_main"] else C_TAG_OTHER_BG)
            c.setStrokeColor(colors.HexColor("#C2D8F7") if tg["is_main"] else colors.HexColor("#B5DFD9"))
            c.setLineWidth(0.75)
            c.roundRect(tx, ty, tg["w"], tg["h"], 4.5, stroke=1, fill=1)
            c.setFont("YP-Bold", tg["rel_sz"])
            c.setFillColor(C_BLUE if tg["is_main"] else C_TEAL)
            if tg["act"]:
                c.drawCentredString(tg["cx"], tg["cy"] + 1.9, tg["rel"])
                c.setFont("YP-Regular", tg["act_sz"])
                c.setFillColor(C_INK_BODY)
                c.drawCentredString(tg["cx"], tg["cy"] - 7.8, tg["act"])
            else:
                c.drawCentredString(tg["cx"], tg["cy"] - 2.6, tg["rel"])

        # 8. 最后绘制节点卡片（盖在连线端点上方，干干净净）
        for p in people:
            nm = p["name"]
            role = p.get("role", "")
            x0, y0, x1, y1 = node_rects[nm]
            bw, bh = x1 - x0, y1 - y0
            cx_n, cy_n = (x0 + x1) / 2, (y0 + y1) / 2
            is_c = nm == center

            if is_c:
                c.setFillColor(C_NAVY)
                c.roundRect(x0, y0, bw, bh, 7, stroke=0, fill=1)
                name_color = colors.white
                role_color = colors.HexColor("#B8CBE0")
            else:
                c.setFillColor(colors.white)
                c.setStrokeColor(C_NODE_BORDER)
                c.setLineWidth(1.0)
                c.roundRect(x0, y0, bw, bh, 7, stroke=1, fill=1)
                name_color = C_NAVY
                role_color = C_INK_MUTED

            # 简化过长括号显示
            disp_name = self._trunc(nm, "YP-Bold", 10.5 if is_c else 9.8, bw - 10)
            c.setFont("YP-Bold", 10.5 if is_c else 9.8)
            c.setFillColor(name_color)
            if role:
                c.drawCentredString(cx_n, cy_n + 2.5, disp_name)
                disp_role = self._trunc(role, "YP-Regular", 7.6, bw - 10)
                c.setFont("YP-Regular", 7.6)
                c.setFillColor(role_color)
                c.drawCentredString(cx_n, cy_n - 10.5, disp_role)
            else:
                c.drawCentredString(cx_n, cy_n - 3.5, disp_name)

        c.restoreState()


# ── Markdown 解析器 ──
def parse_markdown_blocks(md_text: str) -> list[dict[str, Any]]:
    """将标准影谱人物评估 Markdown 解析为结构化块序列。"""
    lines = md_text.splitlines()
    blocks: list[dict[str, Any]] = []
    i = 0
    n = len(lines)

    while i < n:
        line = lines[i].rstrip()
        stripped = line.strip()

        if not stripped or stripped == "---" or stripped == "***":
            i += 1
            continue

        # 图片占位行 ![...](...)（PDF 中由矢量关系图专页替代）
        if re.match(r"^!\[.*?\]\(.*?\)$", stripped):
            blocks.append({"type": "image_ref", "raw": stripped})
            i += 1
            continue

        # 标题
        m_h = re.match(r"^(#{1,4})\s+(.+)$", stripped)
        if m_h:
            blocks.append({"type": f"h{len(m_h.group(1))}", "text": m_h.group(2).strip()})
            i += 1
            continue

        # 表格
        if stripped.startswith("|") and i + 1 < n and re.match(r"^\|[\s:\-|]+\|$", lines[i + 1].strip()):
            tbl_lines = [stripped]
            i += 2  # 跳过分隔行
            while i < n and lines[i].strip().startswith("|"):
                tbl_lines.append(lines[i].strip())
                i += 1
            rows = []
            for tl in tbl_lines:
                cells = [c.strip() for c in tl.strip("|").split("|")]
                rows.append(cells)
            blocks.append({"type": "table", "rows": rows})
            continue

        # 列表项（无序）
        if re.match(r"^[-*]\s+", stripped):
            items = []
            while i < n and re.match(r"^[-*]\s+", lines[i].strip()):
                items.append(re.sub(r"^[-*]\s+", "", lines[i].strip()))
                i += 1
            blocks.append({"type": "bullets", "items": items})
            continue

        # 普通段落（合并连续非空行）
        para_lines = [stripped]
        i += 1
        while i < n:
            nxt = lines[i].strip()
            if (
                not nxt
                or nxt == "---"
                or re.match(r"^#{1,4}\s+", nxt)
                or nxt.startswith("|")
                or re.match(r"^[-*]\s+", nxt)
                or re.match(r"^!\[.*?\]\(.*?\)$", nxt)
            ):
                break
            para_lines.append(nxt)
            i += 1
        blocks.append({"type": "para", "text": " ".join(para_lines)})

    return blocks


def extract_meta_from_md(md_text: str) -> dict[str, str]:
    """从 Markdown 头部自动提取片名、口径、稿本说明。"""
    meta = {"title": "未命名剧本", "scope": "", "draft": "", "script_type": "电影文学剧本"}
    m_h1 = re.search(r"^#\s+(.+)$", md_text, re.M)
    if m_h1:
        h1 = m_h1.group(1).strip()
        m_t = re.search(r"《([^》]+)》", h1)
        if m_t:
            meta["title"] = m_t.group(1).strip()
        if "｜" in h1:
            meta["scope"] = h1.split("｜", 1)[1].strip()
        elif "|" in h1:
            meta["scope"] = h1.split("|", 1)[1].strip()

    m_draft = re.search(r"\*\*依据稿本\*\*[：:]\s*(.+)", md_text)
    if m_draft:
        draft_line = m_draft.group(1).strip()
        if "电视剧" in draft_line or "剧集" in draft_line:
            meta["script_type"] = "电视剧剧本"
        # 提取简洁稿本标签
        m_ver = re.search(r"(v\d+(?:\.\d+)?|初稿|修改稿|定稿|第[一二三四五六七八九十\d]+稿)", draft_line, re.I)
        meta["draft"] = m_ver.group(1) if m_ver else meta["script_type"]

    return meta


# ── 文档构建器 ──
class YingpuCharDocTemplate(BaseDocTemplate):
    def __init__(
        self,
        filename: str,
        script_title: str,
        subtitle: str,
        script_type: str,
        draft_label: str,
        logo_path: Path,
    ):
        super().__init__(filename, pagesize=A4, leftMargin=38, rightMargin=38, topMargin=76, bottomMargin=58)
        self.script_title = script_title
        self.subtitle = subtitle
        self.script_type = script_type
        self.draft_label = draft_label
        self.logo_path = logo_path

        # 3 种页面母版：封面 / 常规内页 / 人物关系图专页
        cover_frame = Frame(0, 0, PAGE_W, PAGE_H, leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0, id="cover")
        body_frame = Frame(38, 58, PAGE_W - 76, PAGE_H - 134, leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0, id="body")
        net_frame = Frame(36, 48, PAGE_W - 72, PAGE_H - 96, leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0, id="network")

        self.addPageTemplates([
            PageTemplate(id="Cover", frames=[cover_frame], onPage=self._draw_cover),
            PageTemplate(id="Body", frames=[body_frame], onPage=self._draw_body_chrome),
            PageTemplate(id="Network", frames=[net_frame], onPage=self._draw_network_chrome),
        ])

    def _draw_cover(self, c: rl_canvas.Canvas, doc: BaseDocTemplate) -> None:
        c.saveState()
        # 1. 封面暖灰底色 + 底部深炭托底 + 300 DPI 同心涟漪与风衣人物剪影
        c.setFillColor(C_COVER_BG)
        c.rect(0, 0, PAGE_W, PAGE_H, stroke=0, fill=1)
        c.setFillColor(colors.HexColor("#242424"))
        c.rect(0, 0, PAGE_W, 56, stroke=0, fill=1)
        art_path = ASSETS_DIR / "cover_ripple_figure.png"
        if art_path.exists():
            # 对应原样张 y=460..795（高 335pt，距底边 47pt）
            c.drawImage(
                str(art_path),
                0,
                PAGE_H - 795,
                width=PAGE_W,
                height=335,
            )

        # 2. 右上角影谱 INPUT 彩色 Logo
        if self.logo_path.exists():
            # 原始 1026x390 比例 2.63:1 -> 绘制宽 84pt 高 32pt
            c.drawImage(
                str(self.logo_path),
                PAGE_W - 44 - 84,
                PAGE_H - 36 - 32,
                width=84,
                height=32,
                mask="auto",
                preserveAspectRatio=True,
            )

        # 3. 居中英文眉标 C H A R A C T E R   A S S E S S M E N T
        c.setFont("YP-Regular", 9.0)
        c.setFillColor(C_INK_BODY)
        eyebrow = "C H A R A C T E R   A S S E S S M E N T"
        c.drawCentredString(PAGE_W / 2.0, PAGE_H - 196, eyebrow)

        # 4. 大主标题：人物评估（Bold）+ 报告（Regular）
        t1, t2 = "人物评估", "报告"
        sz = 44
        w1 = pdfmetrics.stringWidth(t1, "YP-Bold", sz)
        w2 = pdfmetrics.stringWidth(t2, "YP-Regular", sz)
        start_x = (PAGE_W - (w1 + w2)) / 2.0
        title_y = PAGE_H - 252
        c.setFillColor(C_INK_DARK)
        c.setFont("YP-Bold", sz)
        c.drawString(start_x, title_y, t1)
        c.setFont("YP-Regular", sz)
        c.drawString(start_x + w1, title_y, t2)

        # 5. 片名 《...》
        title_str = f"《{self.script_title}》"
        t_sz = 20
        while t_sz > 13 and pdfmetrics.stringWidth(title_str, "YP-Bold", t_sz) > PAGE_W - 96:
            t_sz -= 1
        c.setFont("YP-Bold", t_sz)
        c.setFillColor(C_INK_DARK)
        c.drawCentredString(PAGE_W / 2.0, PAGE_H - 314, title_str)

        # 6. 稿本与确认范围副标
        sub_sz = 11.2
        sub_text = self.subtitle
        while sub_sz > 8.5 and pdfmetrics.stringWidth(sub_text, "YP-Regular", sub_sz) > PAGE_W - 96:
            sub_sz -= 0.5
        c.setFont("YP-Regular", sub_sz)
        c.setFillColor(C_INK_BODY)
        c.drawCentredString(PAGE_W / 2.0, PAGE_H - 344, sub_text)

        # 7. 底部白色 AI 辅助声明
        c.setFont("YP-Regular", 9.0)
        c.setFillColor(colors.HexColor("#DCDAD4"))
        c.drawCentredString(
            PAGE_W / 2.0,
            26,
            "本报告由 AI 辅助生成，仅供创作参考。重要判断请结合剧本原稿复核。",
        )
        c.restoreState()

    def _draw_body_chrome(self, c: rl_canvas.Canvas, doc: BaseDocTemplate) -> None:
        c.saveState()
        # 暖白纸底
        c.setFillColor(C_PAGE_BG)
        c.rect(0, 0, PAGE_W, PAGE_H, stroke=0, fill=1)

        # 顶部页眉：左 影谱 logo | 人物评估报告，右 《片名》 稿本
        hdr_y = PAGE_H - 46
        if self.logo_path.exists():
            c.drawImage(
                str(self.logo_path),
                38,
                hdr_y - 4,
                width=58,
                height=22,
                mask="auto",
                preserveAspectRatio=True,
            )
        # 细竖线
        c.setFillColor(colors.HexColor("#C7C5BF"))
        c.rect(104, hdr_y, 0.8, 13, stroke=0, fill=1)
        c.setFont("YP-Regular", 9.5)
        c.setFillColor(C_INK_MUTED)
        c.drawString(113, hdr_y + 2.5, "人物评估报告")

        right_txt = f"《{self.script_title}》" + (f"  {self.draft_label}" if self.draft_label else "")
        c.drawRightString(PAGE_W - 38, hdr_y + 2.5, right_txt)

        # 顶部细横线
        c.setFillColor(C_RULE)
        c.rect(38, PAGE_H - 66, PAGE_W - 76, 0.65, stroke=0, fill=1)

        # 底部细横线 + 页脚 + 两位页码（封面不计入内页页码，正文第一页为 01）
        c.setFillColor(C_RULE)
        c.rect(38, 48, PAGE_W - 76, 0.65, stroke=0, fill=1)
        c.setFont("YP-Regular", 8.5)
        c.setFillColor(C_INK_MUTED)
        c.drawString(38, 30, f"影谱人物评估  /  {self.script_type}")
        pg_num = max(1, doc.page - 1)
        c.setFont("YP-Bold", 9.5)
        c.setFillColor(C_INK_DARK)
        c.drawRightString(PAGE_W - 38, 30, f"{pg_num:02d}")
        c.restoreState()

    def _draw_network_chrome(self, c: rl_canvas.Canvas, doc: BaseDocTemplate) -> None:
        c.saveState()
        c.setFillColor(colors.white)
        c.rect(0, 0, PAGE_W, PAGE_H, stroke=0, fill=1)
        # 底部细横线 + 页脚
        c.setFillColor(C_TBL_BORDER)
        c.rect(36, 44, PAGE_W - 72, 0.7, stroke=0, fill=1)
        c.setFont("YP-Regular", 8.5)
        c.setFillColor(C_INK_MUTED)
        c.drawString(36, 26, "本页由 AI 辅助整理，供剧本创作讨论，内容以原稿为准。")
        pg_num = max(1, doc.page - 1)
        c.setFont("YP-Bold", 9.5)
        c.setFillColor(C_BLUE)
        c.drawRightString(PAGE_W - 36, 26, f"{pg_num:02d}")
        c.restoreState()


def build_styled_table(
    rows: list[list[str]],
    content_w: float,
    dim_scores: dict[str, str] | None = None,
) -> Table:
    """构建自动换行、表头续排、比例合理的专业表格；坐标卡首列自动嵌入对应维度彩色分数。"""
    if not rows:
        return Spacer(1, 1)
    ncols = max(len(r) for r in rows)
    hdr_joined = " ".join(rows[0])
    is_score_summary = (ncols == 8 and "综合分" in hdr_joined)
    is_coord_5col = (ncols == 5 and "维度" in rows[0][0])
    is_coord_card = (ncols == 4 and ("维度" in rows[0][0] or "分析维度" in rows[0][0]))

    # 按列数智能分配列宽
    if is_score_summary:
        # 全剧人物四维打分总表：人物 | 定位 | 结构 | 观念 | 欲望 | 伦理 | 综合分 | 一句话核心评价
        col_widths = [
            content_w * 0.11,
            content_w * 0.15,
            content_w * 0.065,
            content_w * 0.065,
            content_w * 0.065,
            content_w * 0.065,
            content_w * 0.08,
            content_w * 0.40,
        ]
    elif is_coord_5col:
        # V3.0 五列人物坐标卡：维度 | 取值 | 证据 | 破口 | 评分与说明
        col_widths = [
            content_w * 0.075,
            content_w * 0.205,
            content_w * 0.275,
            content_w * 0.220,
            content_w * 0.225,
        ]
    elif is_coord_card:
        # 人物坐标卡四列表格：维度(含嵌分) / 取值 / 证据 / 破口
        col_widths = [content_w * 0.105, content_w * 0.235, content_w * 0.355, content_w * 0.305]
    elif ncols == 4:
        col_widths = [content_w * 0.17, content_w * 0.17, content_w * 0.34, content_w * 0.32]
    elif ncols == 3 and ("阶段" in rows[0][0]):
        # 起点/转折/落点表
        col_widths = [content_w * 0.11, content_w * 0.56, content_w * 0.33]
    elif ncols == 3:
        # 关系三行对照表
        col_widths = [content_w * 0.16, content_w * 0.42, content_w * 0.42]
    elif ncols == 2:
        col_widths = [content_w * 0.24, content_w * 0.76]
    else:
        col_widths = [content_w / ncols] * ncols

    th_style = ParagraphStyle(
        "TblHeader",
        fontName="YP-Bold",
        fontSize=8.6 if is_score_summary else 8.8,
        leading=13.0,
        textColor=colors.white,
        wordWrap="CJK",
    )
    th_center = ParagraphStyle(
        "TblHeaderC",
        parent=th_style,
        alignment=TA_CENTER,
    )
    td_style = ParagraphStyle(
        "TblCell",
        fontName="YP-Regular",
        fontSize=8.2 if is_score_summary else 8.1,
        leading=13.0 if is_score_summary else 12.6,
        textColor=C_INK_BODY,
        wordWrap="CJK",
    )
    td_first_style = ParagraphStyle(
        "TblFirstCell",
        fontName="YP-Bold",
        fontSize=8.3,
        leading=12.8,
        textColor=C_NAVY,
        wordWrap="CJK",
    )

    def _score_cell_para(val_txt: str, is_total: bool = False) -> Paragraph:
        clean_v = re.sub(r"[*`]", "", val_txt).strip()
        col_hex = "#6E6C65"
        try:
            fv = float(re.sub(r"[^\d.]", "", clean_v))
            col_hex = "#175AC1" if fv >= 8.0 else ("#00796F" if fv >= 6.5 else "#B83B2A")
        except Exception:
            pass
        st = ParagraphStyle(
            "TblScore",
            fontName="YP-Bold" if is_total else "YP-Bold",
            fontSize=9.2 if is_total else 8.6,
            leading=13.0,
            alignment=TA_CENTER,
        )
        return Paragraph(f'<font color="{col_hex}">{html.escape(clean_v)}</font>', st)

    def _dim_with_score_para(cell_txt: str) -> Paragraph:
        clean_dim = re.sub(r"[*`]", "", cell_txt).strip()
        base_key = clean_dim.replace("维", "")
        sc_val = None
        if dim_scores:
            sc_val = dim_scores.get(clean_dim) or dim_scores.get(base_key)
        if not sc_val:
            return Paragraph(md_inline_to_rl(cell_txt), td_first_style)
        col_hex = "#6E6C65"
        suffix = ""
        try:
            fv = float(re.sub(r"[^\d.]", "", sc_val))
            col_hex = "#175AC1" if fv >= 8.0 else ("#00796F" if fv >= 6.5 else "#B83B2A")
            suffix = " 分"
        except Exception:
            pass
        markup = (
            f'<font name="YP-Bold" color="#162E49">{html.escape(clean_dim)}</font>'
            f'<br/><font name="YP-Bold" size="8.4" color="{col_hex}">{html.escape(sc_val)}{suffix}</font>'
        )
        return Paragraph(markup, td_first_style)

    def _rating_explain_para(cell_txt: str) -> Paragraph:
        """五列坐标卡第 5 列：自动识别开头分数（如 '8.5分：...' 或 '**8.5分** ...'）并着色凸显。"""
        txt = cell_txt.strip()
        m = re.match(r"^(?:\*\*)?(\d+(?:\.\d+)?\s*分?|—)(?:\*\*)?[：:\s]*(.*)$", txt)
        if m:
            sc_raw, rest = m.group(1).strip(), m.group(2).strip()
            col_hex = "#6E6C65"
            try:
                fv = float(re.sub(r"[^\d.]", "", sc_raw))
                col_hex = "#175AC1" if fv >= 8.0 else ("#00796F" if fv >= 6.5 else "#B83B2A")
                if not sc_raw.endswith("分"):
                    sc_raw += " 分"
            except Exception:
                pass
            markup = f'<font name="YP-Bold" size="8.6" color="{col_hex}">{html.escape(sc_raw)}</font>'
            if rest:
                markup += f'<br/>{md_inline_to_rl(rest)}'
            return Paragraph(markup, td_style)
        return Paragraph(md_inline_to_rl(txt), td_style)

    data = []
    for r_idx, r in enumerate(rows):
        padded = r + [""] * (ncols - len(r))
        row_cells = []
        for c_idx, cell in enumerate(padded):
            if r_idx == 0:
                use_st = th_center if (is_score_summary and 2 <= c_idx <= 6) else th_style
                hdr_txt = "维度得分" if (is_coord_card and c_idx == 0 and dim_scores) else cell
                row_cells.append(Paragraph(md_inline_to_rl(hdr_txt), use_st))
            elif is_score_summary and 2 <= c_idx <= 6:
                row_cells.append(_score_cell_para(cell, is_total=(c_idx == 6)))
            elif is_coord_5col and c_idx == 4:
                row_cells.append(_rating_explain_para(cell))
            elif c_idx == 0 and is_coord_card and dim_scores:
                row_cells.append(_dim_with_score_para(cell))
            elif c_idx == 0:
                row_cells.append(Paragraph(md_inline_to_rl(cell), td_first_style))
            else:
                row_cells.append(Paragraph(md_inline_to_rl(cell), td_style))
        data.append(row_cells)

    tbl = Table(data, colWidths=col_widths, repeatRows=1)
    style_cmds = [
        ("BACKGROUND", (0, 0), (-1, 0), C_NAVY),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE" if is_score_summary else "TOP"),
        ("TOPPADDING", (0, 0), (-1, 0), 5.5),
        ("BOTTOMPADDING", (0, 0), (-1, 0), 5.5),
        ("TOPPADDING", (0, 1), (-1, -1), 4.0),
        ("BOTTOMPADDING", (0, 1), (-1, -1), 4.0),
        ("LEFTPADDING", (0, 0), (-1, -1), 4.5 if (is_score_summary or is_coord_5col) else 5.5),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4.5 if (is_score_summary or is_coord_5col) else 5.5),
        ("GRID", (0, 0), (-1, -1), 0.5, C_TBL_BORDER),
        ("LINEBELOW", (0, 0), (-1, 0), 1.0, C_NAVY),
    ]
    for r_idx in range(1, len(data)):
        if r_idx % 2 == 0:
            style_cmds.append(("BACKGROUND", (0, r_idx), (-1, r_idx), C_TBL_ALT))
        if is_score_summary:
            style_cmds.append(("BACKGROUND", (6, r_idx), (6, r_idx), C_TAG_MAIN_BG))
        if is_coord_5col:
            style_cmds.append(("BACKGROUND", (4, r_idx), (4, r_idx), colors.HexColor("#F4F7FC")))
    tbl.setStyle(TableStyle(style_cmds))
    return tbl


def split_h2_eyebrow_title(h2_text: str) -> tuple[str, str]:
    """将 '陈家栋（栋哥）｜人物塑造整体评价' 拆成 (眉标='人物塑造整体评价', 主标题='陈家栋（栋哥）')。"""
    if "｜" in h2_text:
        left, right = [x.strip() for x in h2_text.split("｜", 1)]
        return right, left
    if "|" in h2_text:
        left, right = [x.strip() for x in h2_text.split("|", 1)]
        return right, left
    return "影谱人物评估", h2_text.strip()


def render_pdf(data: dict[str, Any], pdf_path: Path) -> None:
    register_fonts()
    logo_path = ASSETS_DIR / "yingpu-logo.png"
    md_text = data["markdown"]
    meta = extract_meta_from_md(md_text)
    script_title = data["title"] or meta["title"]
    script_type = meta["script_type"]
    draft_label = meta["draft"]
    subtitle = " / ".join(part for part in (script_type, meta["scope"]) if part)
    blocks = parse_markdown_blocks(md_text)
    content_w = PAGE_W - 76

    # 正文样式（统一 TA_LEFT + wordWrap="CJK"，紧凑精致，配角稳稳 1 页收官）
    p_body = ParagraphStyle(
        "Body",
        fontName="YP-Regular",
        fontSize=9.3,
        leading=15.0,
        textColor=C_INK_BODY,
        spaceAfter=5.5,
        alignment=TA_LEFT,
        wordWrap="CJK",
    )
    p_bullet = ParagraphStyle(
        "Bullet",
        fontName="YP-Regular",
        fontSize=9.2,
        leading=15.0,
        textColor=C_INK_BODY,
        leftIndent=12,
        firstLineIndent=-8,
        spaceAfter=5,
        alignment=TA_LEFT,
        wordWrap="CJK",
    )
    p_meta = ParagraphStyle(
        "Meta",
        fontName="YP-Regular",
        fontSize=9.0,
        leading=14.8,
        textColor=C_INK_MUTED,
        spaceAfter=6,
        wordWrap="CJK",
    )

    story: list[Flowable] = []

    # ── 第 1 页：封面 ──
    story.append(NextPageTemplate("Body"))
    story.append(PageBreak())

    h2_count = 0
    h3_count = 0
    skip_until_next_h2 = False
    first_body_h2 = True
    current_dim_scores: dict[str, str] = {}

    idx = 0
    while idx < len(blocks):
        b = blocks[idx]
        btype = b["type"]

        # 跳过 H1 及其紧跟的“评估口径/依据稿本”行（已放到封面与页眉）
        if btype == "h1":
            idx += 1
            continue
        if btype == "para" and (b["text"].startswith("**评估口径**") or b["text"].startswith("**依据稿本**")):
            idx += 1
            continue

        if btype == "h2":
            skip_until_next_h2 = False
            current_dim_scores = {}
            h2_count += 1
            h2_text = b["text"]

            # 遇到“人物关系图”章节且有 net.json：插入整页矢量关系图专页
            if "关系图" in h2_text:
                story.append(NextPageTemplate("Network"))
                story.append(PageBreak())
                story.append(
                    NetworkPageFlowable(
                        net_data=data,
                        script_title=script_title,
                        draft_label=draft_label,
                        bookmark_key=f"h2_{h2_count}",
                    )
                )
                story.append(NextPageTemplate("Body"))
                story.append(PageBreak())
                first_body_h2 = True  # 下一页已经是新页，不要再重复 PageBreak
                skip_until_next_h2 = True
                idx += 1
                continue

            # 普通二级大章节：非第一块时另起新页，确保每大模块开篇清爽如样张
            if not first_body_h2:
                story.append(PageBreak())
            first_body_h2 = False

            eyebrow, main_title = split_h2_eyebrow_title(h2_text)
            show_badge = ("整体评价" in h2_text) or ("总览" in h2_text) or ("评估档案" in h2_text) or (h2_count == 1)
            story.append(
                SectionBanner(
                    eyebrow=eyebrow,
                    title=main_title,
                    bookmark_key=f"h2_{h2_count}",
                    bookmark_label=h2_text,
                    show_badge=show_badge,
                )
            )
            story.append(Spacer(1, 6))
            idx += 1
            continue

        if skip_until_next_h2:
            idx += 1
            continue

        if btype == "h3":
            h3_text = b["text"]
            # V3.0 整体修改意见：把标题和紧随的段落合成为一个蓝色高亮行动卡片
            if "整体修改意见" in h3_text or "修改意见" == h3_text:
                rev_parts = []
                j = idx + 1
                while j < len(blocks) and blocks[j]["type"] in ("para", "bullets"):
                    if blocks[j]["type"] == "para":
                        rev_parts.append(blocks[j]["text"])
                    else:
                        rev_parts.extend(blocks[j]["items"])
                    j += 1
                if rev_parts:
                    story.append(Spacer(1, 4))
                    story.append(RevisionCallout(" ".join(rev_parts), content_w, title=h3_text))
                    story.append(Spacer(1, 6))
                    idx = j
                    continue

            h3_count += 1
            story.append(Spacer(1, 6))
            story.append(SubHeadingFlowable(h3_text, content_w, bookmark_key=f"h3_{h3_count}"))
            idx += 1
            continue

        if btype == "h4":
            story.append(Spacer(1, 4))
            story.append(Paragraph(f'<font name="YP-Bold" color="#162E49">{html.escape(b["text"])}</font>', p_body))
            idx += 1
            continue

        if btype == "para":
            txt = b["text"].strip()
            # V3.0 四维得分行：**四维得分**：结构 8.5 ｜ 观念 8.0 ｜ 欲望 8.5 ｜ 伦理 7.5 ｜ 综合 8.1
            m_sc = re.match(r"^\*\*四维得分\*\*[：:]\s*(.+)$", txt)
            if m_sc:
                raw_items = re.split(r"[｜|]", m_sc.group(1))
                parsed_scores = []
                for it in raw_items:
                    it = it.strip()
                    m_kv = re.match(r"^([^\s\d—-]+)\s+(.+)$", it)
                    if m_kv:
                        parsed_scores.append((m_kv.group(1).strip(), m_kv.group(2).strip()))
                if parsed_scores:
                    current_dim_scores = {k: v for k, v in parsed_scores if "综合" not in k}
                    story.append(ScoreStripFlowable(parsed_scores, content_w))
                    story.append(Spacer(1, 8))
                    idx += 1
                    continue

            # V3.0 坐标卡正下方「他的“不肯”」一句式点睛栏：**他的“不肯”**：...
            m_ref = re.match(r"^\*\*(?:他的|她的|人物的)?[“\"「]?不肯[”\"」]?\*\*[：:]\s*(.+)$", txt)
            if m_ref:
                story.append(RefusalStrip(m_ref.group(1).strip(), content_w))
                story.append(Spacer(1, 6))
                idx += 1
                continue

            # 整段纯加粗（且不是“**字段名**：...”键值对）：渲染为样张同款暖灰左竖线核心提要框
            is_full_bold = txt.startswith("**") and txt.endswith("**") and txt.count("**") == 2 and not re.match(r"^\*\*[^*]{2,12}\*\*[：:]", txt)
            if is_full_bold:
                clean_txt = txt[2:-2].strip()
                story.append(VerdictCallout(clean_txt, content_w))
                story.append(Spacer(1, 9))
            else:
                story.append(Paragraph(md_inline_to_rl(txt), p_body))
            idx += 1
            continue

        if btype == "bullets":
            for item in b["items"]:
                story.append(Paragraph(f'<font name="YP-Bold" color="#175AC1">▪ </font>{md_inline_to_rl(item)}', p_bullet))
            story.append(Spacer(1, 4))
            idx += 1
            continue

        if btype == "table":
            story.append(Spacer(1, 2))
            story.append(build_styled_table(b["rows"], content_w, dim_scores=current_dim_scores or None))
            story.append(Spacer(1, 6))
            idx += 1
            continue

        if btype == "image_ref":
            idx += 1
            continue

        idx += 1

    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    doc = YingpuCharDocTemplate(
        filename=str(pdf_path),
        script_title=script_title,
        subtitle=subtitle,
        script_type=script_type,
        draft_label=draft_label,
        logo_path=logo_path,
    )
    doc.build(story)


def main(source, output):
    data = json.loads(source.read_text(encoding="utf-8"))
    draft = source.with_suffix(".md")
    draft.write_text(data["markdown"], encoding="utf-8")
    with redirect_stdout(sys.stderr):
        if validate(draft):
            sys.exit(1)
    render_pdf(data, output)
    pages = len(PdfReader(output).pages)
    files = [{"path": str(output)}]
    manifest = output.with_suffix(".manifest.json")
    manifest.write_text(json.dumps({"version": 1, "files": files}, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(dict(status="succeeded", path=str(output), pages=pages,
                          files=files, manifest_path=str(manifest)), ensure_ascii=False))


if __name__ == "__main__":
    main(*map(Path, sys.argv[1:]))
