#!/usr/bin/env python3
"""Pure-Python ReportLab 5-Chapter Executive Editorial PDF Report Engine.

Zero Chrome / zero headless browser dependencies.
Features:
- Bundled DingTalk JinBuTi + Noto Sans SC fonts & Yingpu official logos
- Box-free blue-cinema poster cover with 2 capsules & producer-oriented 【改编定位】
- Two-pass build for exact real page numbers on the full-bleed gradient CONTENTS page
- 5 refined per-chapter color themes (Blue / Amber / Teal / Lake Green / Soft Coral)
- Dynamic vector faction character relationship graph (Section 1.3)
- Adaptive 3-5 stage narrative structure cards (Section 2.4)
- Pure-vector sentiment bar + weighted pill tag matrix (Section 3.2) & compact no-feedback card
- Pure-vector plot density & key scene emotion bar charts (Sections 4.1 & 5.1)
- Enlarged solid-fill chapter bottom takeaway boxes & automatic multi-page table pagination
"""

from __future__ import annotations

import argparse
import io
import json
import math
import sys
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

from PIL import Image
from reportlab.lib.colors import Color, HexColor
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import Paragraph, Table, TableStyle

SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_ROOT = SCRIPT_DIR.parent
ASSETS_DIR = SKILL_ROOT / "assets"
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from cjk_fonts import register_reportlab_cjk_fonts

PW, PH = A4
MX = 44.0
CW = PW - 2 * MX
TOP_Y = PH - 64.0
BOTTOM_Y = 56.0

INK = "#1E293B"
BODY = "#334155"
MUTED = "#64748B"

THEMES = {
    "01": {"primary": "#1D6FD1", "dark": "#12468A", "tint": "#EDF5FF", "header_bg": "#DCEBFF", "border": "#B8D6FA", "zebra": "#F7FAFF"},
    "02": {"primary": "#D48216", "dark": "#8F5208", "tint": "#FFF8EB", "header_bg": "#FDECC8", "border": "#F2CF8D", "zebra": "#FFFDF7"},
    "03": {"primary": "#0D8A8F", "dark": "#0A5C60", "tint": "#EDF9FA", "header_bg": "#D5F2F3", "border": "#9BD8DB", "zebra": "#F6FCFC"},
    "04": {"primary": "#1D7F5F", "dark": "#11543E", "tint": "#EDF8F4", "header_bg": "#D2EFE4", "border": "#9BD8C2", "zebra": "#F6FCF9"},
    "05": {"primary": "#C95443", "dark": "#8F3123", "tint": "#FDF2F0", "header_bg": "#F9DDD8", "border": "#EEB5AC", "zebra": "#FEF8F7"},
}

FORMAT_LABEL_MAP = {
    "movie": "院线电影开发",
    "series": "剧集开发",
    "short_drama": "微短剧开发",
}


class ChineseBodyParagraph(Paragraph):
    """Paragraph with CJK-friendly wrapping."""
    pass


def _load_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


class EditorialPDFBuilder:
    def __init__(self, work_dir: Path, f_reg: str, f_bold: str, f_dt: str):
        self.work_dir = work_dir
        self.f_reg = f_reg
        self.f_bold = f_bold
        self.f_dt = f_dt

        self.intent = _load_json(work_dir / "user_intent.json")
        self.ov = _load_json(work_dir / "overview.json")
        self.ad = _load_json(work_dir / "adaptation.json")
        self.po = _load_json(work_dir / "public_opinion.json")
        self.pp = _load_json(work_dir / "plot_points.json")
        self.ks = _load_json(work_dir / "key_scenes.json")

        bi = self.ov.get("basic_info", {})
        self.book_title = str(bi.get("title") or self.intent.get("book_title") or "未命名小说").strip("《》 ")
        self.author = str(bi.get("author") or self.intent.get("author") or "未注明").strip()
        self.word_count = str(bi.get("word_count") or "未注明").strip()
        self.target_format = str(self.intent.get("target_format") or "series").strip()
        self.format_label = FORMAT_LABEL_MAP.get(self.target_format, "剧集开发")
        self.genre_tags = str(self.ad.get("genre_tags") or bi.get("genre_tags") or "都市 · 情感").strip()
        self.recommended_volume = str(self.ad.get("recommended_volume") or self.intent.get("volume_plan") or "待评估").strip()

        self.cover_bg = ASSETS_DIR / "cover-cinema-bg.jpg"
        self.logo_white = ASSETS_DIR / "yingpu-logo.png"
        self.logo_dark = ASSETS_DIR / "yingpu-logo-dark.png"

        self.c: Canvas | None = None
        self.page_num = 0
        self.cur_theme = THEMES["01"]
        self.y = TOP_Y
        self.chapter_pages: dict[str, int] = {}

    # ------------------------------------------------------------------
    # Low-level page & chrome helpers
    # ------------------------------------------------------------------
    def _new_interior_page(self, theme: dict[str, str]):
        self.c.showPage()
        self.page_num += 1
        self.cur_theme = theme
        self._draw_interior_chrome(theme)
        self.y = TOP_Y

    def _ensure_space(self, needed: float):
        if self.y - needed < BOTTOM_Y:
            self._new_interior_page(self.cur_theme)

    def _draw_interior_chrome(self, theme: dict[str, str]):
        c = self.c
        hy = PH - 44.0
        c.setStrokeColor(HexColor(theme["border"]))
        c.setLineWidth(0.9)
        c.roundRect(MX, hy, CW, 20.0, 3.0, fill=0, stroke=1)
        pill_txt = f"《{self.book_title}》影视化改编开发评估报告"
        pw_box = pdfmetrics.stringWidth(pill_txt, self.f_bold, 8.5) + 28.0
        px = (PW - pw_box) / 2.0
        c.setFillColor(HexColor(theme["tint"]))
        c.rect(px, hy + 0.6, pw_box, 18.8, fill=1, stroke=0)
        c.setStrokeColor(HexColor(theme["border"]))
        c.line(px, hy, px, hy + 20.0)
        c.line(px + pw_box, hy, px + pw_box, hy + 20.0)
        c.setFillColor(HexColor(theme["dark"]))
        c.setFont(self.f_bold, 8.5)
        c.drawCentredString(PW / 2.0, hy + 6.6, pill_txt)

        if self.logo_dark.is_file():
            with Image.open(self.logo_dark) as im:
                lw, lh = im.size
            tw_lg = 54.0
            th_lg = tw_lg * (lh / lw)
            c.drawImage(ImageReader(str(self.logo_dark)), MX, 17.0, width=tw_lg, height=th_lg, mask="auto")
        c.setFillColor(HexColor(MUTED))
        c.setFont(self.f_bold, 8.6)
        c.drawRightString(PW - MX, 22.0, f"{self.page_num:02d}")

    def _draw_chapter_opener(self, num: str, title: str):
        theme = THEMES[num]
        self._new_interior_page(theme)
        self.chapter_pages[num] = self.page_num
        c = self.c
        y = PH - 88.0
        c.setFillColor(HexColor(theme["primary"]))
        c.setFont(self.f_dt, 38.0)
        c.drawCentredString(PW / 2.0, y, num)
        y -= 28.0
        c.setFillColor(HexColor(INK))
        c.setFont(self.f_dt, 18.5)
        c.drawCentredString(PW / 2.0, y, title)
        self.y = y - 16.0

    def _draw_sub_bar(self, num: str, title: str):
        self._ensure_space(42.0)
        c = self.c
        theme = self.cur_theme
        bar_h = 22.5
        by = self.y - bar_h
        c.setFillColor(HexColor(theme["tint"]))
        c.roundRect(MX, by, CW, bar_h, 5.0, fill=1, stroke=0)
        c.setFillColor(HexColor(theme["primary"]))
        c.roundRect(MX + 4.0, by + 3.0, 23.0, 16.5, 4.0, fill=1, stroke=0)
        c.setFillColor(HexColor("#FFFFFF"))
        c.setFont(self.f_bold, 8.3)
        c.drawCentredString(MX + 15.5, by + 8.1, num)
        c.setFillColor(HexColor(theme["dark"]))
        c.setFont(self.f_bold, 10.2)
        c.drawString(MX + 34.0, by + 7.3, title)
        self.y = by - 9.0

    def _draw_paginated_table(self, headers: list[str], rows: list[list[Any]], col_widths: list[float]):
        """Draws a clean pastel-header table that automatically splits across pages with repeated header."""
        if not rows:
            return
        theme = self.cur_theme
        th_st = ParagraphStyle("th", fontName=self.f_bold, fontSize=8.1, leading=11.5, textColor=HexColor(theme["dark"]), wordWrap="CJK")
        hdr_row = [ChineseBodyParagraph(escape(str(h)), th_st) for h in headers]

        def _make_style(n_rows: int) -> TableStyle:
            ts = [
                ("BACKGROUND", (0, 0), (-1, 0), HexColor(theme["header_bg"])),
                ("LINEABOVE", (0, 0), (-1, 0), 1.2, HexColor(theme["primary"])),
                ("LINEBELOW", (0, 0), (-1, 0), 0.8, HexColor(theme["border"])),
                ("LINEBELOW", (0, 1), (-1, -1), 0.45, HexColor("#E2E8F0")),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("LEFTPADDING", (0, 0), (-1, -1), 6.0),
                ("RIGHTPADDING", (0, 0), (-1, -1), 6.0),
                ("TOPPADDING", (0, 0), (-1, -1), 4.8),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4.8),
            ]
            for i in range(1, n_rows):
                if i % 2 == 0:
                    ts.append(("BACKGROUND", (0, i), (-1, i), HexColor(theme["zebra"])))
            return TableStyle(ts)

        idx = 0
        while idx < len(rows):
            avail = self.y - BOTTOM_Y
            if avail < 64.0:
                self._new_interior_page(theme)
                avail = self.y - BOTTOM_Y

            chunk: list[list[Any]] = [hdr_row]
            best_tbl = None
            best_h = 0.0
            while idx < len(rows):
                candidate = chunk + [rows[idx]]
                t = Table(candidate, colWidths=col_widths)
                t.setStyle(_make_style(len(candidate)))
                _, th = t.wrap(CW, avail)
                if th <= avail or len(chunk) == 1:
                    chunk = candidate
                    best_tbl = t
                    best_h = th
                    idx += 1
                    if th > avail:
                        break
                else:
                    break
            if best_tbl is not None:
                best_tbl.drawOn(self.c, MX, self.y - best_h)
                self.y -= (best_h + 12.0)
            if idx < len(rows):
                self._new_interior_page(theme)

    def _draw_conclusion_box(self, heading: str, text: str):
        if not text:
            return
        st = ParagraphStyle("cn", fontName=self.f_reg, fontSize=8.9, leading=14.0, textColor=HexColor("#FFFFFF"), wordWrap="CJK")
        p = ChineseBodyParagraph(escape(text), st)
        _, hp = p.wrap(CW - 32.0, 120.0)
        box_h = max(74.0, hp + 40.0)
        self._ensure_space(box_h + 10.0)
        box_y = self.y - box_h
        c = self.c
        theme = self.cur_theme
        c.setFillColor(HexColor(theme["primary"]))
        c.roundRect(MX, box_y, CW, box_h, 8.0, fill=1, stroke=0)
        c.setFillColor(HexColor("#FFFFFF"))
        c.setFont(self.f_dt, 11.4)
        c.drawString(MX + 16.0, box_y + box_h - 21.0, heading)
        c.setStrokeColor(HexColor(theme["header_bg"]))
        c.setLineWidth(0.7)
        c.line(MX + 16.0, box_y + box_h - 28.0, MX + CW - 16.0, box_y + box_h - 28.0)
        p.drawOn(c, MX + 16.0, box_y + box_h - 33.0 - hp)
        self.y = box_y - 12.0

    # ------------------------------------------------------------------
    # Page 1: Box-Free Blue-Cinema Poster Cover
    # ------------------------------------------------------------------
    def _draw_cover(self):
        c = self.c
        self.page_num = 1
        if self.cover_bg.is_file():
            c.drawImage(ImageReader(str(self.cover_bg)), 0, 0, width=PW, height=PH)
        else:
            c.setFillColor(HexColor("#0B2A6F"))
            c.rect(0, 0, PW, PH, fill=1, stroke=0)

        # Top white Yingpu logo
        if self.logo_white.is_file():
            with Image.open(self.logo_white) as im:
                lw, lh = im.size
            tw_lg = 112.0
            th_lg = tw_lg * (lh / lw)
            c.drawImage(ImageReader(str(self.logo_white)), (PW - tw_lg) / 2.0, PH - 96.0, width=tw_lg, height=th_lg, mask="auto")

        # Hero Title (DingTalk JinBuTi, auto-fit width)
        t_str = f"《{self.book_title}》"
        fs = 42.0
        while fs > 24.0 and pdfmetrics.stringWidth(t_str, self.f_dt, fs) > (PW - 108.0):
            fs -= 2.0
        c.setFillColor(HexColor("#FFFFFF"))
        c.setFont(self.f_dt, fs)
        c.drawCentredString(PW / 2.0, PH - 184.0, t_str)

        c.setFillColor(HexColor("#E8F4FF"))
        c.setFont(self.f_dt, 23.0)
        c.drawCentredString(PW / 2.0, PH - 224.0, "影视化改编开发评估报告")

        # ONLY TWO CAPSULES (DingTalk JinBuTi)
        cap1 = f"开发方向  ｜  {self.format_label}"
        cap2 = f"作品类型  ｜  {self.genre_tags}"
        cf_sz = 10.2
        w1 = pdfmetrics.stringWidth(cap1, self.f_dt, cf_sz) + 32.0
        w2 = pdfmetrics.stringWidth(cap2, self.f_dt, cf_sz) + 32.0
        gap = 14.0
        tot_w = w1 + w2 + gap
        if tot_w > PW - 96.0:
            cf_sz = 9.0
            w1 = pdfmetrics.stringWidth(cap1, self.f_dt, cf_sz) + 24.0
            w2 = pdfmetrics.stringWidth(cap2, self.f_dt, cf_sz) + 24.0
            tot_w = w1 + w2 + gap
        x1 = (PW - tot_w) / 2.0
        cy = PH - 274.0
        ch = 28.0

        c.setFillColor(HexColor("#1F77E5"))
        c.setStrokeColor(HexColor("#8CC8FF"))
        c.setLineWidth(1.0)
        c.roundRect(x1, cy, w1, ch, ch / 2.0, fill=1, stroke=1)
        c.setFillColor(HexColor("#FFFFFF"))
        c.setFont(self.f_dt, cf_sz)
        c.drawCentredString(x1 + w1 / 2.0, cy + 9.2, cap1)

        x2 = x1 + w1 + gap
        c.setFillColor(Color(0.08, 0.22, 0.45, alpha=0.68))
        c.setStrokeColor(HexColor("#A9D6FF"))
        c.roundRect(x2, cy, w2, ch, ch / 2.0, fill=1, stroke=1)
        c.setFillColor(HexColor("#FFFFFF"))
        c.drawCentredString(x2 + w2 / 2.0, cy + 9.2, cap2)

        # Clean airy hairline divider (generously inset inside the tilted glowing frame!)
        tx = 112.0
        div_y = cy - 26.0
        c.setStrokeColor(Color(1, 1, 1, alpha=0.35))
        c.setLineWidth(0.75)
        c.line(tx, div_y, PW - tx, div_y)

        # Box-free poster typography: 【项目档案】
        ty = div_y - 30.0
        c.setFillColor(HexColor("#FFFFFF"))
        c.setFont(self.f_bold, 12.0)
        c.drawString(tx, ty, "【项目档案】")

        ty -= 24.0
        c.setFillColor(HexColor("#E8F2FF"))
        c.setFont(self.f_reg, 10.4)
        c.drawString(tx, ty, f"原著作品：《{self.book_title}》    ｜    原著作者：{self.author}")

        # Inline blue pills for 原著体量 & 建议体量
        ty -= 26.0
        c.drawString(tx, ty, "原著体量")
        px = tx + 50.0
        pw1 = pdfmetrics.stringWidth(self.word_count, self.f_bold, 9.4) + 18.0
        c.setFillColor(HexColor("#1D6FD1"))
        c.roundRect(px, ty - 4.0, pw1, 18.0, 9.0, fill=1, stroke=0)
        c.setFillColor(HexColor("#FFFFFF"))
        c.setFont(self.f_bold, 9.4)
        c.drawCentredString(px + pw1 / 2.0, ty + 1.2, self.word_count)

        px2 = px + pw1 + 14.0
        c.setFillColor(HexColor("#E8F2FF"))
        c.setFont(self.f_reg, 10.4)
        c.drawString(px2, ty, "建议体量")
        px3 = px2 + 50.0
        vol_txt = self.recommended_volume
        pw2 = min(PW - tx - px3, pdfmetrics.stringWidth(vol_txt, self.f_bold, 9.2) + 18.0)
        c.setFillColor(HexColor("#1D6FD1"))
        c.roundRect(px3, ty - 4.0, pw2, 18.0, 9.0, fill=1, stroke=0)
        c.setFillColor(HexColor("#FFFFFF"))
        c.setFont(self.f_bold, 9.2)
        c.drawCentredString(px3 + pw2 / 2.0, ty + 1.2, vol_txt)

        # Box-free poster typography: 【改编定位】
        ty -= 38.0
        c.setFillColor(HexColor("#FFFFFF"))
        c.setFont(self.f_bold, 12.0)
        c.drawString(tx, ty, "【改编定位】")

        pos_txt = str(self.ad.get("cover_positioning") or self.ov.get("basic_info", {}).get("synopsis", "")[:110]).strip()
        pos_st = ParagraphStyle("cpos", fontName=self.f_reg, fontSize=10.2, leading=16.8, textColor=HexColor("#EEF6FF"), wordWrap="CJK")
        p_pos = ChineseBodyParagraph(escape(pos_txt), pos_st)
        _, hp = p_pos.wrap(PW - 2 * tx, 140.0)
        p_pos.drawOn(c, tx, ty - 10.0 - hp)

    # ------------------------------------------------------------------
    # Page 2: Full-Bleed Gradient CONTENTS Page (with real page numbers)
    # ------------------------------------------------------------------
    def _draw_toc_page(self, toc_pages: dict[str, int]):
        c = self.c
        c.showPage()
        self.page_num = 2

        # Smooth vertical teal-to-royal-blue gradient
        stops = [(0.0, (20, 68, 156)), (0.52, (25, 119, 199)), (1.0, (38, 186, 194))]
        steps = 120
        sh = PH / steps
        for i in range(steps):
            t = i / (steps - 1)
            if t <= 0.52:
                k = t / 0.52
                r0, g0, b0 = stops[0][1]
                r1, g1, b1 = stops[1][1]
            else:
                k = (t - 0.52) / 0.48
                r0, g0, b0 = stops[1][1]
                r1, g1, b1 = stops[2][1]
            r = (r0 + (r1 - r0) * k) / 255.0
            g = (g0 + (g1 - g0) * k) / 255.0
            b = (b0 + (b1 - b0) * k) / 255.0
            c.setFillColor(Color(r, g, b))
            c.rect(0, i * sh, PW, sh + 1.0, fill=1, stroke=0)

        # Thin white inset frame with open top-left CONTENTS notch
        fx, fy, fw, fh = 32.0, 32.0, PW - 64.0, PH - 64.0
        c.setStrokeColor(Color(1, 1, 1, alpha=0.68))
        c.setLineWidth(1.0)
        p = c.beginPath()
        p.moveTo(fx + 148.0, fy + fh)
        p.lineTo(fx + fw, fy + fh)
        p.lineTo(fx + fw, fy)
        p.lineTo(fx, fy)
        p.lineTo(fx, fy + fh - 54.0)
        c.drawPath(p, fill=0, stroke=1)

        c.setFillColor(HexColor("#FFFFFF"))
        c.setFont(self.f_dt, 23.0)
        c.drawString(fx + 6.0, fy + fh - 14.0, "CONTENTS")
        c.setFillColor(HexColor("#D8F3FA"))
        c.setFont(self.f_reg, 9.6)
        c.drawString(fx + 6.0, fy + fh - 36.0, f"《{self.book_title}》影视化改编开发评估报告 · 目录")

        entries = [
            ("00", "全篇总评估结论 · 一页拍板", ["四选一强力度立项拍板、四维体检红绿灯与止损/双轨出路"]),
            ("01", "小说信息总览", ["故事概述、主线叙事脉络、主要人物小传与阵营关系图谱"]),
            ("02", "原著诊断与改编策略", ["原著六维核心诊断（含人物驱动力体检）、对标验真与保/改/删/补动刀清单", "按故事类型自适应选型的叙事结构与阶段节奏总览"]),
            ("03", "受众反馈分析", ["多平台精准口碑信源、纯矢量情感标签矩阵与改编必保/避雷清单"]),
            ("04", "全书情节点地图", ["全书叙事段落密度分布与改编取舍总览（逐条明细见 .md）"]),
            ("05", "原著名场面清单", ["名场面情感类型分布与精选必保名场面（原文摘录见 .md）"]),
        ]
        y = PH - 146.0
        for num, title, subs in entries:
            pg = toc_pages.get(num, 0)
            pg_str = f"{pg:02d}" if pg else "--"
            c.setFillColor(HexColor("#FFFFFF"))
            c.setFont(self.f_dt, 14.0)
            c.drawString(62.0, y, f"{num}.")
            c.setFont(self.f_bold, 12.6)
            c.drawString(94.0, y + 0.5, title)

            # Dotted leader
            tw = pdfmetrics.stringWidth(title, self.f_bold, 12.6)
            dot_x1 = 94.0 + tw + 12.0
            dot_x2 = PW - 92.0
            if dot_x2 > dot_x1 + 10.0:
                c.setStrokeColor(Color(1, 1, 1, alpha=0.42))
                c.setLineWidth(0.8)
                c.setDash(1.2, 3.2)
                c.line(dot_x1, y + 4.5, dot_x2, y + 4.5)
                c.setDash()

            c.setFillColor(HexColor("#FFFFFF"))
            c.setFont(self.f_dt, 13.0)
            c.drawRightString(PW - 62.0, y, pg_str)

            y -= 18.5
            c.setFillColor(HexColor("#E0F4FC"))
            c.setFont(self.f_reg, 8.9)
            for sub in subs:
                c.drawString(98.0, y, f"·  {sub}")
                y -= 15.5
            y -= 16.0

        # White Yingpu logo cleanly at bottom of TOC
        if self.logo_white.is_file():
            with Image.open(self.logo_white) as im:
                lw, lh = im.size
            tw_lg = 86.0
            th_lg = tw_lg * (lh / lw)
            c.drawImage(ImageReader(str(self.logo_white)), (PW - tw_lg) / 2.0, 56.0, width=tw_lg, height=th_lg, mask="auto")

    # ------------------------------------------------------------------
    # Page 3: 全篇总评估结论 · 一页拍板 (Executive Verdict)
    # ------------------------------------------------------------------
    def _draw_executive_verdict(self):
        ev = self.ad.get("executive_verdict")
        if not isinstance(ev, dict) or not ev.get("one_liner"):
            return

        verdict_styles = {
            "strong": {"bg": "#15803D", "tint": "#ECFDF5", "border": "#86EFAC", "dark": "#14532D", "tag": "强烈建议立项"},
            "conditional": {"bg": "#12468A", "tint": "#EDF5FF", "border": "#93C5FD", "dark": "#0F3468", "tag": "有条件推荐开发"},
            "caution": {"bg": "#B45309", "tint": "#FFFBEB", "border": "#FCD34D", "dark": "#78350F", "tag": "谨慎观望 / 建议改道"},
            "reject": {"bg": "#B91C1C", "tint": "#FEF2F2", "border": "#FCA5A5", "dark": "#7F1D1D", "tag": "不建议开发"},
        }
        light_colors = {
            "green": ("#15803D", "#DCFCE7", "#86EFAC"),
            "amber": ("#B45309", "#FEF3C7", "#FCD34D"),
            "red": ("#B91C1C", "#FEE2E2", "#FCA5A5"),
        }
        vs = verdict_styles.get(str(ev.get("level", "conditional")).lower(), verdict_styles["conditional"])
        v_theme = {"primary": vs["bg"], "dark": vs["dark"], "tint": vs["tint"], "header_bg": vs["tint"], "border": vs["border"], "zebra": vs["tint"]}

        self._new_interior_page(v_theme)
        self.chapter_pages["00"] = self.page_num
        c = self.c

        y = PH - 76.0
        c.setFillColor(HexColor(vs["bg"]))
        c.setFont(self.f_dt, 11.4)
        c.drawString(MX, y, "EXECUTIVE VERDICT  ｜  全篇总评估结论 · 一页拍板")
        c.setFillColor(HexColor(MUTED))
        c.setFont(self.f_reg, 8.3)
        c.drawRightString(PW - MX, y + 1.0, f"评估方向：{self.format_label}  ·  {self.genre_tags}")

        # 1. Hero Solid Verdict Banner
        banner_h = 112.0
        by = y - 10.0 - banner_h
        c.setFillColor(HexColor(vs["bg"]))
        c.roundRect(MX, by, CW, banner_h, 9.0, fill=1, stroke=0)

        badge_txt = str(ev.get("badge") or vs["tag"])
        bw = pdfmetrics.stringWidth(badge_txt, self.f_dt, 15.2) + 30.0
        c.setFillColor(Color(1, 1, 1, alpha=0.18))
        c.setStrokeColor(Color(1, 1, 1, alpha=0.72))
        c.setLineWidth(1.1)
        c.roundRect(MX + 16.0, by + banner_h - 38.0, bw, 26.0, 13.0, fill=1, stroke=1)
        c.setFillColor(HexColor("#FFFFFF"))
        c.setFont(self.f_dt, 15.2)
        c.drawCentredString(MX + 16.0 + bw / 2.0, by + banner_h - 30.0, badge_txt)

        sub_tag = str(ev.get("sub_tag") or "")
        if sub_tag:
            c.setFillColor(Color(1, 1, 1, alpha=0.88))
            c.setFont(self.f_bold, 8.6)
            c.drawRightString(MX + CW - 16.0, by + banner_h - 28.5, sub_tag[:34])

        c.setStrokeColor(Color(1, 1, 1, alpha=0.28))
        c.setLineWidth(0.75)
        c.line(MX + 16.0, by + banner_h - 46.0, MX + CW - 16.0, by + banner_h - 46.0)

        v_st = ParagraphStyle("vst", fontName=self.f_bold, fontSize=10.2, leading=15.8, textColor=HexColor("#FFFFFF"), wordWrap="CJK")
        p_v = ChineseBodyParagraph(escape(str(ev.get("one_liner", ""))), v_st)
        _, hv = p_v.wrap(CW - 32.0, 62.0)
        p_v.drawOn(c, MX + 16.0, by + banner_h - 52.0 - hv)

        # 2. Four-Dimension Scorecard
        y = by - 14.0
        sc_h = 84.0
        scy = y - sc_h
        scorecard = ev.get("scorecard", [])[:4]
        if scorecard:
            gap = 9.0
            cw4 = (CW - (len(scorecard) - 1) * gap) / len(scorecard)
            sc_body = ParagraphStyle("scb", fontName=self.f_reg, fontSize=7.5, leading=10.8, textColor=HexColor(BODY), wordWrap="CJK")
            for idx, item in enumerate(scorecard):
                sx = MX + idx * (cw4 + gap)
                fg, bg, bd = light_colors.get(str(item.get("light", "amber")).lower(), light_colors["amber"])
                c.setFillColor(HexColor("#FFFFFF"))
                c.setStrokeColor(HexColor(bd))
                c.setLineWidth(1.0)
                c.roundRect(sx, scy, cw4, sc_h, 7.0, fill=1, stroke=1)
                c.setFillColor(HexColor(bg))
                c.roundRect(sx + 6.0, scy + sc_h - 22.0, cw4 - 12.0, 16.0, 4.0, fill=1, stroke=0)
                c.setFillColor(HexColor(fg))
                c.circle(sx + 14.0, scy + sc_h - 14.0, 3.2, fill=1, stroke=0)
                c.setFont(self.f_bold, 7.5)
                c.drawString(sx + 21.0, scy + sc_h - 16.8, str(item.get("dim", ""))[:8])
                c.setFillColor(HexColor(fg))
                c.setFont(self.f_dt, 10.8)
                c.drawString(sx + 8.0, scy + sc_h - 38.5, str(item.get("status", ""))[:6])
                p_d = ChineseBodyParagraph(escape(str(item.get("desc", ""))), sc_body)
                _, hd = p_d.wrap(cw4 - 16.0, 38.0)
                p_d.drawOn(c, sx + 8.0, scy + sc_h - 43.0 - hd)

        # 3. Dual Evidence Panels (Left = 底牌 | Right = 止损线 / 双轨出路)
        y = scy - 14.0
        dual_h = 248.0
        dy = y - dual_h
        d_gap = 12.0
        dw = (CW - d_gap) / 2.0
        b_st = ParagraphStyle("dbv", fontName=self.f_reg, fontSize=8.2, leading=13.0, textColor=HexColor(BODY), wordWrap="CJK")

        def _draw_panel(x0: float, title: str, bg: str, bd: str, hdr_fg: str, dot_fg: str, items: list[dict[str, Any]]):
            c.setFillColor(HexColor(bg))
            c.setStrokeColor(HexColor(bd))
            c.setLineWidth(0.95)
            c.roundRect(x0, dy, dw, dual_h, 8.0, fill=1, stroke=1)
            c.setFillColor(HexColor(hdr_fg))
            c.setFont(self.f_dt, 10.8)
            c.drawString(x0 + 13.0, dy + dual_h - 22.0, title[:22])
            c.setStrokeColor(HexColor(bd))
            c.setLineWidth(0.7)
            c.line(x0 + 13.0, dy + dual_h - 29.0, x0 + dw - 13.0, dy + dual_h - 29.0)
            cy_i = dy + dual_h - 40.0
            for it in items[:4]:
                head = str(it.get("head", ""))
                detail = str(it.get("detail", ""))
                p = ChineseBodyParagraph(f'<font name="{self.f_bold}" color="{dot_fg}">■ {escape(head)}：</font>{escape(detail)}', b_st)
                _, hi = p.wrap(dw - 26.0, 96.0)
                if cy_i - hi < dy + 8.0:
                    break
                p.drawOn(c, x0 + 13.0, cy_i - hi)
                cy_i -= (hi + 9.5)

        _draw_panel(MX, str(ev.get("left_title") or "值钱的底牌"), "#F6FBF9", "#A7DFCC", "#11543E", "#15803D", ev.get("left_items", []))
        _draw_panel(MX + dw + d_gap, str(ev.get("right_title") or "致命硬伤与开机止损线"), "#FFF7F6", "#F4BFBA", "#8F1D1D", "#B91C1C", ev.get("right_items", []))

        # 4. Bottom 3-Step Action Box
        y = dy - 14.0
        act_h = 166.0
        ay = max(54.0, y - act_h)
        c.setFillColor(HexColor("#F8FAFC"))
        c.setStrokeColor(HexColor("#CBD5E1"))
        c.setLineWidth(1.0)
        c.roundRect(MX, ay, CW, act_h, 8.0, fill=1, stroke=1)
        c.setFillColor(HexColor(INK))
        c.setFont(self.f_dt, 11.0)
        c.drawString(MX + 15.0, ay + act_h - 22.0, str(ev.get("actions_title") or "立项推进清单（下一步立刻落地）"))
        c.setStrokeColor(HexColor("#E2E8F0"))
        c.setLineWidth(0.75)
        c.line(MX + 15.0, ay + act_h - 29.0, MX + CW - 15.0, ay + act_h - 29.0)

        act_st = ParagraphStyle("asv", fontName=self.f_reg, fontSize=8.3, leading=13.0, textColor=HexColor(BODY), wordWrap="CJK")
        cy_a = ay + act_h - 40.0
        for idx, it in enumerate(ev.get("actions", [])[:3], 1):
            c.setFillColor(HexColor(vs["bg"]))
            c.roundRect(MX + 15.0, cy_a - 14.0, 20.0, 16.0, 4.0, fill=1, stroke=0)
            c.setFillColor(HexColor("#FFFFFF"))
            c.setFont(self.f_bold, 8.2)
            c.drawCentredString(MX + 25.0, cy_a - 9.2, f"0{idx}")
            tag = str(it.get("tag", ""))
            detail = str(it.get("detail", ""))
            p = ChineseBodyParagraph(f'<font name="{self.f_bold}" color="{INK}">{escape(tag)}：</font>{escape(detail)}', act_st)
            _, ha = p.wrap(CW - 58.0, 44.0)
            p.drawOn(c, MX + 42.0, cy_a - ha + 2.0)
            cy_a -= max(ha + 11.0, 32.0)

    # ------------------------------------------------------------------
    # Chapter 01: 小说信息总览
    # ------------------------------------------------------------------
    def _draw_ch01(self):
        self._draw_chapter_opener("01", "小说信息总览")
        theme = THEMES["01"]
        bi = self.ov.get("basic_info", {})

        # Left-aligned 250-300 char synopsis lead box
        syn = str(bi.get("synopsis") or "").strip()
        if syn:
            st = ParagraphStyle("syn", fontName=self.f_reg, fontSize=8.8, leading=14.4, textColor=HexColor(INK), wordWrap="CJK")
            p = ChineseBodyParagraph(escape(syn), st)
            _, hp = p.wrap(CW - 26.0, 200.0)
            bh = hp + 20.0
            self._ensure_space(bh + 12.0)
            by = self.y - bh
            self.c.setFillColor(HexColor(theme["tint"]))
            self.c.setStrokeColor(HexColor(theme["border"]))
            self.c.setLineWidth(0.9)
            self.c.roundRect(MX, by, CW, bh, 7.0, fill=1, stroke=1)
            p.drawOn(self.c, MX + 13.0, by + 10.0)
            self.y = by - 14.0

        # 1.1 主线叙事脉络（不限段数：4段以内单行，5段及以上自动优雅换行）
        arcs = self.ov.get("story_arcs", [])
        if arcs:
            self._draw_sub_bar("1.1", "主线叙事脉络")
            # Split into balanced rows of at most 4 cards per row
            rows_arcs: list[list[dict[str, Any]]] = []
            if len(arcs) <= 4:
                rows_arcs = [arcs]
            elif len(arcs) <= 6:
                mid = (len(arcs) + 1) // 2
                rows_arcs = [arcs[:mid], arcs[mid:]]
            else:
                for i in range(0, len(arcs), 4):
                    rows_arcs.append(arcs[i : i + 4])

            b_st = ParagraphStyle("ab1", fontName=self.f_reg, fontSize=7.6, leading=11.4, textColor=HexColor(BODY), wordWrap="CJK")
            global_idx = 0
            for r_idx, row_items in enumerate(rows_arcs):
                n = len(row_items)
                gap = 9.0
                aw = (CW - (n - 1) * gap) / max(n, 1)
                ah = 92.0
                self._ensure_space(ah + 12.0)
                ay = self.y - ah
                for idx, arc in enumerate(row_items):
                    global_idx += 1
                    ax = MX + idx * (aw + gap)
                    self.c.setFillColor(HexColor("#FFFFFF"))
                    self.c.setStrokeColor(HexColor(theme["primary"]))
                    self.c.setLineWidth(0.95)
                    self.c.roundRect(ax, ay, aw, ah, 6.5, fill=1, stroke=1)
                    self.c.setFillColor(HexColor(theme["tint"]))
                    self.c.roundRect(ax + 6.0, ay + ah - 20.0, aw - 12.0, 14.5, 3.5, fill=1, stroke=0)
                    self.c.setFillColor(HexColor(theme["dark"]))
                    self.c.setFont(self.f_bold, 7.4)
                    self.c.drawCentredString(ax + aw / 2.0, ay + ah - 15.2, str(arc.get("stage", f"阶段 {global_idx}")))
                    self.c.setFillColor(HexColor(INK))
                    self.c.setFont(self.f_bold, 8.8)
                    self.c.drawCentredString(ax + aw / 2.0, ay + ah - 34.0, str(arc.get("title", "")))
                    p = ChineseBodyParagraph(escape(str(arc.get("summary", ""))), b_st)
                    _, hp = p.wrap(aw - 14.0, 48.0)
                    p.drawOn(self.c, ax + 7.0, ay + ah - 39.0 - hp)
                    if idx < n - 1:
                        self.c.setFillColor(HexColor(theme["primary"]))
                        self.c.setFont(self.f_bold, 10.5)
                        self.c.drawCentredString(ax + aw + gap / 2.0, ay + ah / 2.0 - 3.0, "›")
                self.y = ay - (10.0 if r_idx < len(rows_arcs) - 1 else 14.0)

        # 1.2 主要人物小传（不设人数上限）
        chars = self.ov.get("characters", [])
        if chars:
            self._draw_sub_bar("1.2", f"主要人物小传（共 {len(chars)} 位核心推动角色）")
            td_b = ParagraphStyle("tdb", fontName=self.f_bold, fontSize=8.1, leading=12.2, textColor=HexColor(INK), wordWrap="CJK")
            td_s = ParagraphStyle("tds", fontName=self.f_reg, fontSize=8.0, leading=12.2, textColor=HexColor(BODY), wordWrap="CJK")
            rows = [
                [
                    ChineseBodyParagraph(escape(str(ch.get("name", ""))), td_b),
                    ChineseBodyParagraph(escape(str(ch.get("role", ""))), td_s),
                    ChineseBodyParagraph(escape(str(ch.get("bio", ""))), td_s),
                ]
                for ch in chars
            ]
            self._draw_paginated_table(["人物", "核心定位", "人物小传（出身处境 · 关键行动 · 命运走向）"], rows, [64.0, 82.0, CW - 146.0])

        # 1.3 核心人物阵营关系图谱与演变轨迹
        rels = self.ov.get("relations", [])
        if chars and rels:
            self._draw_sub_bar("1.3", "核心人物阵营关系图谱与演变轨迹")
            self._draw_faction_graph(chars, rels)
            td_b = ParagraphStyle("tdb2", fontName=self.f_bold, fontSize=8.1, leading=12.2, textColor=HexColor(INK), wordWrap="CJK")
            td_s = ParagraphStyle("tds2", fontName=self.f_reg, fontSize=8.0, leading=12.2, textColor=HexColor(BODY), wordWrap="CJK")
            r_rows = [
                [
                    ChineseBodyParagraph(escape(str(r.get("pair") or f"{r.get('from','')} — {r.get('to','')}")), td_b),
                    ChineseBodyParagraph(escape(str(r.get("trajectory", ""))), td_s),
                ]
                for r in rels
            ]
            self._draw_paginated_table(["人物关系对", "关系性质与全书演变轨迹"], r_rows, [112.0, CW - 112.0])

        self._draw_conclusion_box("本板块核心结论", str(self.ov.get("section_takeaway") or ""))

    def _draw_faction_graph(self, chars: list[dict[str, Any]], rels: list[dict[str, Any]]):
        """Dynamic vector faction relationship graph: Hero centered + up to 3 faction zones + curved arrows."""
        gh = 304.0
        self._ensure_space(gh + 14.0)
        gy = self.y - gh
        c = self.c

        c.setFillColor(HexColor("#FAFCFF"))
        c.setStrokeColor(HexColor("#D6E6FA"))
        c.setLineWidth(0.9)
        c.roundRect(MX, gy, CW, gh, 8.0, fill=1, stroke=1)

        # Legend
        leg_y = gy + gh - 15.0
        c.setStrokeColor(HexColor("#1D6FD1"))
        c.setLineWidth(1.2)
        c.line(MX + CW - 190, leg_y, MX + CW - 170, leg_y)
        c.setFillColor(HexColor(MUTED))
        c.setFont(self.f_reg, 7.2)
        c.drawString(MX + CW - 166, leg_y - 2.5, "明线羁绊/合作")
        c.setStrokeColor(HexColor("#D14B4B"))
        c.setDash(3, 2)
        c.line(MX + CW - 98, leg_y, MX + CW - 78, leg_y)
        c.setDash()
        c.drawString(MX + CW - 74, leg_y - 2.5, "背叛/暗线/敌对")

        # Hero = 1st character; group next up to 7 characters into 2-3 factions
        hero = chars[0]
        others = chars[1:8]
        factions_map: dict[str, list[dict[str, Any]]] = {}
        for ch in others:
            fac = str(ch.get("faction") or "核心阵营").strip()
            factions_map.setdefault(fac, []).append(ch)
        fac_items = list(factions_map.items())[:3]
        if len(factions_map) > 3:
            extra = [ch for _, lst in list(factions_map.items())[3:] for ch in lst]
            fac_items[-1] = (fac_items[-1][0], (fac_items[-1][1] + extra)[:3])

        zone_specs = [
            (MX + 14, gy + 18, 134, gh - 42, "#EFF6FF", "#93C5FD", "#1D4ED8"),
            (MX + CW - 148, gy + gh * 0.50 + 6, 134, gh * 0.50 - 28, "#F5F3FF", "#C4B5FD", "#6D28D9"),
            (MX + CW - 148, gy + 18, 134, gh * 0.50 - 20, "#FEF2F2", "#FCA5A5", "#B91C1C"),
        ]
        if len(fac_items) == 2:
            zone_specs[1] = (MX + CW - 148, gy + 18, 134, gh - 42, "#F5F3FF", "#C4B5FD", "#6D28D9")

        node_pos: dict[str, tuple[tuple[float, float], float, str, str, str, bool]] = {}
        hero_name = str(hero.get("name", ""))
        node_pos[hero_name] = ((MX + CW * 0.50, gy + gh * 0.52), 26.5, str(hero.get("role", ""))[:6], "#1D6FD1", "#12468A", True)

        for z_idx, (fac_name, members) in enumerate(fac_items):
            fx, fy, fw, fh, bg, bd, fg = zone_specs[z_idx]
            c.setFillColor(HexColor(bg))
            c.setStrokeColor(HexColor(bd))
            c.setLineWidth(0.85)
            c.roundRect(fx, fy, fw, fh, 7.0, fill=1, stroke=1)
            c.setFillColor(HexColor(fg))
            c.setFont(self.f_bold, 7.6)
            c.drawString(fx + 8.0, fy + fh - 13.0, fac_name[:12])

            m_cnt = len(members)
            usable_top = fy + fh - 19.0
            usable_bot = fy + 6.0
            span = max(usable_top - usable_bot, 44.0)
            for m_idx, m in enumerate(members):
                if m_cnt == 2:
                    cy_m = usable_top - 22.0 if m_idx == 0 else usable_bot + 22.0
                else:
                    cy_m = usable_top - span * ((m_idx + 0.5) / max(m_cnt, 1))
                r_m = 19.0 if (m_cnt >= 3 or fh < 150.0) else 21.0
                node_pos[str(m.get("name", ""))] = ((fx + fw / 2.0, cy_m), r_m, str(m.get("role", ""))[:6], "#FFFFFF", fg, False)

        # Draw edges
        def _draw_arrowhead(x: float, y: float, ang: float, col: str, sz: float = 5.2):
            c.saveState()
            c.setFillColor(HexColor(col))
            p = c.beginPath()
            p.moveTo(x, y)
            p.lineTo(x - sz * math.cos(ang - 0.42), y - sz * math.sin(ang - 0.42))
            p.lineTo(x - sz * math.cos(ang + 0.42), y - sz * math.sin(ang + 0.42))
            p.close()
            c.drawPath(p, fill=1, stroke=0)
            c.restoreState()

        hero_xy = node_pos[hero_name][0]
        for idx, r in enumerate(rels[:9]):
            a = str(r.get("from") or "").strip()
            b = str(r.get("to") or "").strip()
            if (not a or not b) and "—" in str(r.get("pair", "")):
                parts = [p.strip() for p in str(r["pair"]).split("—", 1)]
                if len(parts) == 2:
                    a, b = parts[0], parts[1]
            if a not in node_pos or b not in node_pos:
                continue
            p1, r1 = node_pos[a][0], node_pos[a][1]
            p2, r2 = node_pos[b][0], node_pos[b][1]
            is_conf = str(r.get("relation_type", "")).lower() == "conflict"
            col = "#D14B4B" if is_conf else "#1D6FD1"
            lbl = str(r.get("short_label") or "")[:13]

            dx, dy = p2[0] - p1[0], p2[1] - p1[1]
            dist = math.hypot(dx, dy) or 1.0
            nx, ny = -dy / dist, dx / dist
            # Bend away from hero if edge connects two non-hero nodes across center
            curve = 0.0
            if a != hero_name and b != hero_name:
                mid_x, mid_y = (p1[0] + p2[0]) / 2.0, (p1[1] + p2[1]) / 2.0
                if abs(p1[0] - p2[0]) > 120.0:
                    curve = -48.0 if mid_y <= hero_xy[1] else 36.0
                else:
                    curve = -22.0 if p1[0] < hero_xy[0] else 0.0
            else:
                other_xy = p2 if a == hero_name else p1
                if other_xy[0] > hero_xy[0] and other_xy[1] < hero_xy[1]:
                    curve = -20.0
                else:
                    curve = 14.0 if (idx % 2 == 0) else -14.0

            mx, my = (p1[0] + p2[0]) / 2.0 + nx * curve, (p1[1] + p2[1]) / 2.0 + ny * curve
            sd = math.hypot(mx - p1[0], my - p1[1]) or 1.0
            sx, sy = p1[0] + (mx - p1[0]) / sd * (r1 + 3.0), p1[1] + (my - p1[1]) / sd * (r1 + 3.0)
            ed = math.hypot(mx - p2[0], my - p2[1]) or 1.0
            ex, ey = p2[0] + (mx - p2[0]) / ed * (r2 + 4.0), p2[1] + (my - p2[1]) / ed * (r2 + 4.0)

            c.saveState()
            c.setStrokeColor(HexColor(col))
            c.setLineWidth(1.1)
            if is_conf:
                c.setDash(3.5, 2.5)
            cp1x, cp1y = sx + 2.0 / 3.0 * (mx - sx), sy + 2.0 / 3.0 * (my - sy)
            cp2x, cp2y = ex + 2.0 / 3.0 * (mx - ex), ey + 2.0 / 3.0 * (my - ey)
            path = c.beginPath()
            path.moveTo(sx, sy)
            path.curveTo(cp1x, cp1y, cp2x, cp2y, ex, ey)
            c.drawPath(path, fill=0, stroke=1)
            c.setDash()
            _draw_arrowhead(ex, ey, math.atan2(ey - cp2y, ex - cp2x), col)
            _draw_arrowhead(sx, sy, math.atan2(sy - cp1y, sx - cp1x), col)

            if lbl:
                lx = 0.25 * sx + 0.5 * mx + 0.25 * ex
                ly = 0.25 * sy + 0.5 * my + 0.25 * ey
                tw = pdfmetrics.stringWidth(lbl, self.f_reg, 7.0) + 9.0
                th = 12.5
                c.setFillColor(HexColor("#FFFFFF"))
                c.setStrokeColor(HexColor(col))
                c.setLineWidth(0.55)
                c.roundRect(lx - tw / 2.0, ly - th / 2.0, tw, th, 6.2, fill=1, stroke=1)
                c.setFillColor(HexColor(col))
                c.setFont(self.f_reg, 7.0)
                c.drawCentredString(lx, ly - 2.5, lbl)
            c.restoreState()

        # Draw nodes on top
        for nm, (pos, rad, tag, fl, st, is_hero) in node_pos.items():
            x, y = pos
            c.saveState()
            if is_hero:
                c.setFillColor(Color(0.11, 0.44, 0.82, alpha=0.14))
                c.circle(x, y, rad + 6.0, fill=1, stroke=0)
            c.setFillColor(HexColor(fl))
            c.setStrokeColor(HexColor(st))
            c.setLineWidth(1.7 if is_hero else 1.2)
            c.circle(x, y, rad, fill=1, stroke=1)
            c.setFillColor(HexColor("#FFFFFF" if is_hero else INK))
            c.setFont(self.f_bold, 11.0 if is_hero else 9.2)
            c.drawCentredString(x, y + (2.4 if tag else -3.4), nm[:5])
            if tag:
                c.setFillColor(HexColor("#DCEBFF" if is_hero else st))
                c.setFont(self.f_reg, 7.0 if is_hero else 6.6)
                c.drawCentredString(x, y - 9.2, tag)
            c.restoreState()

        self.y = gy - 14.0

    # ------------------------------------------------------------------
    # Chapter 02: 原著诊断与改编策略
    # ------------------------------------------------------------------
    def _draw_ch02(self):
        self._draw_chapter_opener("02", "原著诊断与改编策略")
        theme = THEMES["02"]
        c = self.c

        # Legacy Quick-Eval Card (only if executive_verdict is absent, to avoid duplication)
        qe = self.ad.get("quick_eval", {}) if not self.ad.get("executive_verdict") else {}
        if qe:
            card_h = 88.0
            self._ensure_space(card_h + 14.0)
            cy = self.y - card_h
            c.setFillColor(HexColor(theme["tint"]))
            c.setStrokeColor(HexColor(theme["border"]))
            c.setLineWidth(1.0)
            c.roundRect(MX, cy, CW, card_h, 7.0, fill=1, stroke=1)

            c.setFillColor(HexColor(theme["primary"]))
            c.roundRect(MX + 10.0, cy + card_h - 19.0, 92.0, 14.0, 3.5, fill=1, stroke=0)
            c.setFillColor(HexColor("#FFFFFF"))
            c.setFont(self.f_bold, 7.6)
            c.drawCentredString(MX + 56.0, cy + card_h - 14.8, "立项开发快评结论")

            c.setFillColor(HexColor(theme["dark"]))
            c.setFont(self.f_bold, 8.6)
            c.drawString(MX + 110.0, cy + card_h - 15.0, f"综合建议：{qe.get('recommendation', '')}")

            kpi_v = ParagraphStyle("kv", fontName=self.f_bold, fontSize=8.9, leading=12.4, textColor=HexColor(INK), wordWrap="CJK")
            kpi_s = ParagraphStyle("ks", fontName=self.f_reg, fontSize=7.6, leading=11.0, textColor=HexColor(BODY), wordWrap="CJK")
            cols = [
                ("最适合拍成什么", qe.get("best_format", {})),
                ("拍摄难度与花钱点", qe.get("production_difficulty", {})),
                ("最吸引观众的点", qe.get("audience_hook", {})),
                ("最大的改编风险", qe.get("top_risk", {})),
            ]
            col_w = (CW - 20.0) / 4.0
            for i, (lbl, item) in enumerate(cols):
                bx = MX + 10.0 + i * col_w
                if i > 0:
                    c.setStrokeColor(HexColor(theme["border"]))
                    c.setLineWidth(0.6)
                    c.line(bx - 4.0, cy + 10.0, bx - 4.0, cy + card_h - 26.0)
                c.setFillColor(HexColor(theme["dark"]))
                c.setFont(self.f_bold, 7.4)
                c.drawString(bx + 2.0, cy + card_h - 34.0, lbl)
                val = item.get("value", "") if isinstance(item, dict) else str(item)
                note = item.get("note", "") if isinstance(item, dict) else ""
                p_v = ChineseBodyParagraph(escape(str(val)), kpi_v)
                _, hv = p_v.wrap(col_w - 10.0, 24.0)
                p_v.drawOn(c, bx + 2.0, cy + card_h - 38.0 - hv)
                p_s = ChineseBodyParagraph(escape(str(note)), kpi_s)
                _, hs = p_s.wrap(col_w - 10.0, 34.0)
                p_s.drawOn(c, bx + 2.0, cy + 9.0)
            self.y = cy - 14.0

        td_b = ParagraphStyle("tdb", fontName=self.f_bold, fontSize=8.1, leading=12.2, textColor=HexColor(INK), wordWrap="CJK")
        td_s = ParagraphStyle("tds", fontName=self.f_reg, fontSize=8.0, leading=12.2, textColor=HexColor(BODY), wordWrap="CJK")

        # 2.1 原著核心诊断（含人物驱动力体检）
        diags = self.ad.get("diagnostics", [])
        if diags:
            self._draw_sub_bar("2.1", "原著核心诊断（类型 · 受众 · 矛盾 · 人物驱动力与底线）")
            rows = [
                [ChineseBodyParagraph(escape(str(d.get("dimension", ""))), td_b), ChineseBodyParagraph(escape(str(d.get("content", ""))), td_s)]
                for d in diags
            ]
            self._draw_paginated_table(["诊断维度", "核心判断与落地依据"], rows, [92.0, CW - 92.0])

        # 2.2 同类已播对标作品分析
        comps = self.ad.get("comparables", [])
        if comps:
            self._draw_sub_bar("2.2", "同类已播对标作品分析（联网验真）")
            rows = [
                [
                    ChineseBodyParagraph(escape(str(x.get("title", ""))), td_b),
                    ChineseBodyParagraph(escape(str(x.get("spec", ""))), td_s),
                    ChineseBodyParagraph(escape(str(x.get("dimension", ""))), td_s),
                    ChineseBodyParagraph(escape(str(x.get("similarity", ""))), td_s),
                    ChineseBodyParagraph(escape(str(x.get("takeaway", ""))), td_s),
                ]
                for x in comps
            ]
            self._draw_paginated_table(["对标作品", "规格/年份", "对标维度", "核心相似点", "可借鉴之处"], rows, [72.0, 74.0, 82.0, 136.0, CW - 364.0])

        # 2.3 改编动刀清单（保/改/删/补）
        cuts = self.ad.get("adaptation_cuts", [])
        if cuts:
            self._draw_sub_bar("2.3", "改编动刀清单（保 · 改 · 删 · 补，直接锚定原著）")
            badge_cols = {"必须保住": "#15803D", "适度调整": "#B45309", "大刀删减": "#B91C1C", "原创补齐": "#1D4ED8"}
            rows = []
            for x in cuts:
                act = str(x.get("action", ""))
                st_a = ParagraphStyle("ca", fontName=self.f_bold, fontSize=8.1, leading=12.0, textColor=HexColor(badge_cols.get(act, theme["dark"])), wordWrap="CJK")
                rows.append([
                    ChineseBodyParagraph(escape(act), st_a),
                    ChineseBodyParagraph(escape(str(x.get("detail", ""))), td_s),
                    ChineseBodyParagraph(escape(str(x.get("reason", ""))), td_s),
                ])
            self._draw_paginated_table(["动刀动作", "具体落地内容与原著锚点", "为什么要这么改"], rows, [62.0, 268.0, CW - 330.0])

        # 2.4 体量规划与自适应叙事结构方案
        st = self.ad.get("structure", {})
        stages = st.get("stages", [])
        if st and stages:
            self._draw_sub_bar("2.4", f"体量规划与叙事结构方案（{self.recommended_volume}）")
            # Structure selection strip (positive only)
            s_name = str(st.get("name", ""))
            s_reason = str(st.get("reason", ""))
            r_st = ParagraphStyle("rs2", fontName=self.f_reg, fontSize=8.0, leading=11.8, textColor=HexColor(BODY), wordWrap="CJK")
            p_r = ChineseBodyParagraph(f'<font name="{self.f_bold}" color="{theme["dark"]}">选用结构：{escape(s_name)}</font> ｜ {escape(s_reason)}', r_st)
            _, hr = p_r.wrap(CW - 18.0, 48.0)
            sh = max(26.0, hr + 10.0)
            self._ensure_space(sh + 118.0)
            sy = self.y - sh
            c.setFillColor(HexColor(theme["tint"]))
            c.setStrokeColor(HexColor(theme["border"]))
            c.setLineWidth(0.75)
            c.roundRect(MX, sy, CW, sh, 5.0, fill=1, stroke=1)
            p_r.drawOn(c, MX + 9.0, sy + (sh - hr) / 2.0)
            self.y = sy - 10.0

            # Dynamic 3-5 adaptive stage cards
            n = min(max(len(stages), 1), 5)
            gap = 8.0 if n >= 4 else 11.0
            aw = (CW - (n - 1) * gap) / n
            ah = 104.0
            ay = self.y - ah
            b_st = ParagraphStyle("ab2", fontName=self.f_reg, fontSize=7.4 if n >= 4 else 7.8, leading=11.0, textColor=HexColor(BODY), wordWrap="CJK")
            for idx, sg in enumerate(stages[:n]):
                ax = MX + idx * (aw + gap)
                c.setFillColor(HexColor("#FFFFFF"))
                c.setStrokeColor(HexColor(theme["primary"]))
                c.setLineWidth(0.95)
                c.roundRect(ax, ay, aw, ah, 6.5, fill=1, stroke=1)
                c.setFillColor(HexColor(theme["tint"]))
                c.roundRect(ax + 5.0, ay + ah - 20.0, aw - 10.0, 15.0, 3.5, fill=1, stroke=0)
                c.setFillColor(HexColor(theme["dark"]))
                c.setFont(self.f_bold, 7.2)
                c.drawString(ax + 8.0, ay + ah - 15.3, str(sg.get("stage_label", ""))[:8])
                c.setFillColor(HexColor(theme["primary"]))
                c.setFont(self.f_bold, 6.8)
                c.drawRightString(ax + aw - 8.0, ay + ah - 15.3, str(sg.get("range", ""))[:10])
                c.setFillColor(HexColor(INK))
                c.setFont(self.f_bold, 8.4)
                c.drawString(ax + 8.0, ay + ah - 34.0, str(sg.get("title", ""))[:10])
                p = ChineseBodyParagraph(escape(str(sg.get("summary", ""))), b_st)
                _, hp = p.wrap(aw - 16.0, 58.0)
                p.drawOn(c, ax + 8.0, ay + ah - 39.0 - hp)
                if idx < n - 1:
                    c.setFillColor(HexColor(theme["primary"]))
                    c.setFont(self.f_bold, 10.0)
                    c.drawCentredString(ax + aw + gap / 2.0, ay + ah / 2.0 - 3.0, "›")
            self.y = ay - 12.0

            rhythm = st.get("rhythm_table", [])
            if rhythm:
                r_rows = [
                    [
                        ChineseBodyParagraph(escape(str(x.get("range", ""))), td_b),
                        ChineseBodyParagraph(escape(str(x.get("unit_title", ""))), td_b),
                        ChineseBodyParagraph(escape(str(x.get("summary", ""))), td_s),
                    ]
                    for x in rhythm
                ]
                self._draw_paginated_table(["阶段区间", "单元核心定位", "主线推进与追看钩子（完整逐集/分序列见同目录 .md 底料）"], r_rows, [68.0, 118.0, CW - 186.0])

        self._draw_conclusion_box("本板块核心改编底线与决策结论", str(self.ad.get("section_takeaway") or ""))

    # ------------------------------------------------------------------
    # Chapter 03: 受众反馈分析 (Vector Pill Matrix OR Compact No-Feedback Card)
    # ------------------------------------------------------------------
    def _draw_ch03(self):
        self._draw_chapter_opener("03", "受众反馈分析")
        theme = THEMES["03"]
        c = self.c
        has_fb = self.po.get("has_public_feedback")
        if has_fb is None:
            has_fb = bool(self.po.get("tags") or self.po.get("topics"))

        # Compact "无公开口碑声明卡" for unpublished / zero-review manuscripts
        if not has_fb:
            summary = str(self.po.get("summary_line") or "本作品为未公开发表新稿（或全网暂无公开书评索引），无既有书粉历史包袱，全篇改编评估完全立足原著文本本身。").strip()
            st = ParagraphStyle("nf", fontName=self.f_reg, fontSize=9.0, leading=14.6, textColor=HexColor(BODY), wordWrap="CJK")
            p = ChineseBodyParagraph(escape(summary), st)
            _, hp = p.wrap(CW - 32.0, 120.0)
            bh = max(92.0, hp + 54.0)
            by = self.y - bh
            c.setFillColor(HexColor(theme["tint"]))
            c.setStrokeColor(HexColor(theme["border"]))
            c.setLineWidth(1.0)
            c.roundRect(MX, by, CW, bh, 8.0, fill=1, stroke=1)
            c.setFillColor(HexColor(theme["primary"]))
            c.roundRect(MX + 14.0, by + bh - 25.0, 118.0, 16.0, 4.0, fill=1, stroke=0)
            c.setFillColor(HexColor("#FFFFFF"))
            c.setFont(self.f_bold, 8.0)
            c.drawCentredString(MX + 73.0, by + bh - 20.0, "无公开口碑声明")
            p.drawOn(c, MX + 16.0, by + bh - 34.0 - hp)
            self.y = by - 16.0
            self._draw_conclusion_box("本板块说明", str(self.po.get("section_takeaway") or "本作品暂无外部公开书评样本，已自动收口为紧凑声明，核心改编决策详见第 02 章。"))
            return

        # Full feedback view
        sum_line = str(self.po.get("summary_line") or "").strip()
        if sum_line:
            st = ParagraphStyle("kp3", fontName=self.f_reg, fontSize=8.4, leading=13.2, textColor=HexColor(BODY), wordWrap="CJK")
            p = ChineseBodyParagraph(f'<font name="{self.f_bold}" color="{theme["dark"]}">全网口碑速览：</font>{escape(sum_line)}', st)
            _, hp = p.wrap(CW - 22.0, 90.0)
            bh = max(44.0, hp + 16.0)
            by = self.y - bh
            c.setFillColor(HexColor(theme["tint"]))
            c.setStrokeColor(HexColor(theme["border"]))
            c.setLineWidth(0.9)
            c.roundRect(MX, by, CW, bh, 7.0, fill=1, stroke=1)
            p.drawOn(c, MX + 11.0, by + (bh - hp) / 2.0)
            self.y = by - 14.0

        td_b = ParagraphStyle("tdb3", fontName=self.f_bold, fontSize=8.1, leading=12.2, textColor=HexColor(INK), wordWrap="CJK")
        td_s = ParagraphStyle("tds3", fontName=self.f_reg, fontSize=8.0, leading=12.2, textColor=HexColor(BODY), wordWrap="CJK")

        # 3.1 口碑信源覆盖
        srcs = self.po.get("source_overview", [])
        if srcs:
            self._draw_sub_bar("3.1", "公开口碑信源覆盖（分平台精准检索实测）")
            rows = [
                [
                    ChineseBodyParagraph(escape(str(s.get("platform", ""))), td_b),
                    ChineseBodyParagraph(escape(str(s.get("sample", s.get("result", "")))), td_s),
                    ChineseBodyParagraph(escape(str(s.get("note", s.get("value_limitation", "")))), td_s),
                ]
                for s in srcs
            ]
            self._draw_paginated_table(["信源平台", "检索到的核心样本", "参考价值与样本偏差"], rows, [78.0, 198.0, CW - 276.0])

        # 3.2 Pure-Vector Sentiment Bar + Weighted Pill Tag Matrix
        tags = self.po.get("tags", [])
        if tags:
            self._draw_sub_bar("3.2", "读者口碑情感分布与高频标签矩阵")
            self._draw_sentiment_pill_matrix(tags, self.po.get("sentiment_ratio"))

        # 3.3 读者核心讨论焦点
        topics = self.po.get("topics", [])
        if topics:
            self._draw_sub_bar("3.3", "读者核心讨论焦点（夸什么 · 骂什么 · 真实原话）")
            rows = [
                [
                    ChineseBodyParagraph(escape(str(t.get("focus", ""))), td_b),
                    ChineseBodyParagraph(escape(str(t.get("summary", ""))), td_s),
                    ChineseBodyParagraph(escape(str(t.get("quote", ""))), td_s),
                ]
                for t in topics
            ]
            self._draw_paginated_table(["核心争议焦点", "主流读者观点归纳", "代表性公开评价摘录"], rows, [104.0, 198.0, CW - 302.0])

        # 3.4 改编必保与避雷动作清单
        acts = self.po.get("adaptation_actions", [])
        if acts:
            self._draw_sub_bar("3.4", "由读者反馈转化的改编必保与避雷清单")
            tag_cols = {"必须保住": "#0D8A8F", "坚决避雷": "#B91C1C", "必须改写": "#B45309", "重点补强": "#1D4ED8"}
            rows = []
            for a in acts:
                lbl = str(a.get("action", ""))
                st_a = ParagraphStyle("na", fontName=self.f_bold, fontSize=8.1, leading=12.0, textColor=HexColor(tag_cols.get(lbl, theme["dark"])), wordWrap="CJK")
                rows.append([
                    ChineseBodyParagraph(escape(lbl), st_a),
                    ChineseBodyParagraph(escape(str(a.get("feedback", ""))), td_s),
                    ChineseBodyParagraph(escape(str(a.get("plan", ""))), td_s),
                ])
            self._draw_paginated_table(["行动类型", "对应读者反馈点", "影视化落地改法"], rows, [62.0, 196.0, CW - 258.0])

        self._draw_conclusion_box("本板块核心受众结论", str(self.po.get("section_takeaway") or ""))

    def _draw_sentiment_pill_matrix(self, tags: list[dict[str, Any]], ratio: dict[str, Any] | None):
        card_h = 248.0
        self._ensure_space(card_h + 12.0)
        cy = self.y - card_h
        c = self.c
        theme = THEMES["03"]

        c.setFillColor(HexColor("#FFFFFF"))
        c.setStrokeColor(HexColor(theme["border"]))
        c.setLineWidth(0.9)
        c.roundRect(MX, cy, CW, card_h, 8.0, fill=1, stroke=1)

        # Percentages require counted review samples; tags alone are not a sample.
        pos_list = [t for t in tags if str(t.get("sentiment", "")).lower() in ("positive", "正面")]
        neu_list = [t for t in tags if str(t.get("sentiment", "")).lower() in ("neutral", "中性")]
        neg_list = [t for t in tags if str(t.get("sentiment", "")).lower() in ("negative", "负面")]
        if isinstance(ratio, dict):
            p_pct, u_pct, n_pct = (float(ratio[k]) for k in ("positive", "neutral", "negative"))
        else:
            p_pct = u_pct = n_pct = 0

        bar_x, bar_w, bar_y, bar_ht = MX + 16.0, CW - 32.0, cy + card_h - 35.0, 14.0
        c.setFillColor(HexColor(MUTED))
        c.setFont(self.f_bold, 7.9)
        c.drawString(bar_x, bar_y + 18.5, f"已采集样本的口碑倾向（汇总 {len(tags)} 组评价标签）")
        if ratio is None:
            c.setFillColor(HexColor("#F1F5F9"))
            c.roundRect(bar_x, bar_y, bar_w, bar_ht, 7.0, fill=1, stroke=0)
            c.setFillColor(HexColor(MUTED))
            c.setFont(self.f_reg, 7.3)
            c.drawCentredString(bar_x + bar_w / 2.0, bar_y + 4.1, "无可计数的评论样本，仅展示定性标签，不计算声量比例")

        w_pos, w_neu, w_neg = bar_w * (p_pct / 100.0), bar_w * (u_pct / 100.0), bar_w * (n_pct / 100.0)
        if w_pos > 2:
            c.setFillColor(HexColor("#0D8A8F"))
            c.roundRect(bar_x, bar_y, min(bar_w, w_pos + 6.0), bar_ht, 7.0, fill=1, stroke=0)
        if w_neg > 2:
            c.setFillColor(HexColor("#C94A3F"))
            c.roundRect(max(bar_x, bar_x + w_pos + w_neu - 6.0), bar_y, min(bar_w, w_neg + 6.0), bar_ht, 7.0, fill=1, stroke=0)
        if w_neu > 2:
            c.setFillColor(HexColor("#64748B"))
            c.rect(bar_x + w_pos, bar_y, w_neu, bar_ht, fill=1, stroke=0)
        c.setFillColor(HexColor("#FFFFFF"))
        c.setFont(self.f_bold, 7.3)
        if w_pos >= 58:
            c.drawCentredString(bar_x + w_pos / 2.0, bar_y + 4.1, f"正面夸点 {p_pct:g}%")
        if w_neu >= 56:
            c.drawCentredString(bar_x + w_pos + w_neu / 2.0, bar_y + 4.1, f"热梗/中性 {u_pct:g}%")
        if w_neg >= 58:
            c.drawCentredString(bar_x + w_pos + w_neu + w_neg / 2.0, bar_y + 4.1, f"负面吐槽 {n_pct:g}%")

        # Dual pill walls
        col_gap = 12.0
        sub_w = (CW - 32.0 - col_gap) / 2.0
        sub_h = card_h - 60.0
        sub_y = cy + 13.0

        def _draw_pills(x0: float, y_top: float, max_w: float, items: list[tuple[str, int, str]]):
            pal = {
                "pos_1": ("#0D8A8F", "#0D8A8F", "#FFFFFF"),
                "pos_2": ("#D8F3F4", "#76C7CB", "#0A5C60"),
                "pos_3": ("#F3FBFC", "#B2E0E2", "#2C6E72"),
                "neu_1": ("#E8EEF5", "#94A3B8", "#334155"),
                "neu_2": ("#F4F7FA", "#CBD5E1", "#475569"),
                "neg_1": ("#C94A3F", "#C94A3F", "#FFFFFF"),
                "neg_2": ("#FDECEB", "#F2A8A2", "#9E2A22"),
                "neg_3": ("#FFF7F6", "#F7C9C5", "#B5453C"),
            }
            cx, cy_p, rh = x0, y_top, 0.0
            for lbl, tier, kind in items[:12]:
                if tier == 1:
                    fnt, fs, ph, px = self.f_dt, 10.6, 23.0, 10.0
                elif tier == 2:
                    fnt, fs, ph, px = self.f_bold, 8.9, 19.5, 8.8
                else:
                    fnt, fs, ph, px = self.f_reg, 8.0, 17.5, 7.5
                pw = pdfmetrics.stringWidth(lbl, fnt, fs) + 2 * px
                if cx > x0 and (cx + pw) > (x0 + max_w):
                    cx = x0
                    cy_p -= (rh + 7.0)
                    rh = 0.0
                if cy_p - ph < sub_y + 6.0:
                    break
                rh = max(rh, ph)
                bg, bd, fg = pal[f"{kind}_{min(tier, 2 if kind == 'neu' else 3)}"]
                c.setFillColor(HexColor(bg))
                c.setStrokeColor(HexColor(bd))
                c.setLineWidth(0.75)
                c.roundRect(cx, cy_p - ph, pw, ph, ph / 2.0, fill=1, stroke=1)
                c.setFillColor(HexColor(fg))
                c.setFont(fnt, fs)
                c.drawCentredString(cx + pw / 2.0, cy_p - ph + (ph - fs) / 2.0 + 1.4, lbl)
                cx += pw + 6.0

        lx = MX + 16.0
        c.setFillColor(HexColor("#F4FBFB"))
        c.setStrokeColor(HexColor("#B9E3E5"))
        c.roundRect(lx, sub_y, sub_w, sub_h, 7.0, fill=1, stroke=1)
        c.setFillColor(HexColor("#0A5C60"))
        c.setFont(self.f_bold, 8.6)
        c.drawString(lx + 10.0, sub_y + sub_h - 17.0, "读者买账的点 · 夸点与出圈热梗")
        c.setStrokeColor(HexColor("#CDECEC"))
        c.line(lx + 10.0, sub_y + sub_h - 23.0, lx + sub_w - 10.0, sub_y + sub_h - 23.0)
        left_items = [(str(t.get("label", "")), int(t.get("tier", 2)), "pos") for t in pos_list] + [
            (str(t.get("label", "")), int(t.get("tier", 2)), "neu") for t in neu_list
        ]
        left_items.sort(key=lambda x: x[1])
        _draw_pills(lx + 10.0, sub_y + sub_h - 32.0, sub_w - 20.0, left_items)

        rx = lx + sub_w + col_gap
        c.setFillColor(HexColor("#FFF8F7"))
        c.setStrokeColor(HexColor("#F5C2BE"))
        c.roundRect(rx, sub_y, sub_w, sub_h, 7.0, fill=1, stroke=1)
        c.setFillColor(HexColor("#9E2A22"))
        c.setFont(self.f_bold, 8.6)
        c.drawString(rx + 10.0, sub_y + sub_h - 17.0, "读者吐槽的点 · 核心争议与雷区")
        c.setStrokeColor(HexColor("#FAD9D6"))
        c.line(rx + 10.0, sub_y + sub_h - 23.0, rx + sub_w - 10.0, sub_y + sub_h - 23.0)
        right_items = sorted([(str(t.get("label", "")), int(t.get("tier", 2)), "neg") for t in neg_list], key=lambda x: x[1])
        _draw_pills(rx + 10.0, sub_y + sub_h - 32.0, sub_w - 20.0, right_items)

        self.y = cy - 14.0

    # ------------------------------------------------------------------
    # Chapter 04: 全书情节点地图 (Lake Green)
    # ------------------------------------------------------------------
    def _draw_ch04(self):
        self._draw_chapter_opener("04", "全书情节点地图")
        theme = THEMES["04"]
        c = self.c
        segs = self.pp.get("segments", [])
        total_pts = sum(int(s.get("point_count") or len(s.get("points", [])) or 0) for s in segs) or len(self.pp.get("plot_points", []))

        if segs:
            self._draw_sub_bar("4.1", f"全书 {len(segs)} 大叙事段落密度分布（共提炼 {total_pts} 个情节点）")
            row_step = 18.5
            dh = max(72.0, len(segs) * row_step + 24.0)
            self._ensure_space(dh + 12.0)
            dy = self.y - dh
            c.setFillColor(HexColor("#FFFFFF"))
            c.setStrokeColor(HexColor(theme["border"]))
            c.setLineWidth(0.9)
            c.roundRect(MX, dy, CW, dh, 7.0, fill=1, stroke=1)

            counts = [int(s.get("point_count") or len(s.get("points", [])) or 1) for s in segs]
            max_cnt = max(max(counts), 1)
            start_y = dy + dh - 20.0
            for idx, seg in enumerate(segs):
                ry = start_y - idx * row_step
                cnt = counts[idx]
                rating = str(seg.get("rating", "必保"))
                col = "#D48216" if ("压缩" in rating or "注水" in rating or "删" in rating) else "#1D7F5F"
                c.setFillColor(HexColor(INK))
                c.setFont(self.f_bold, 7.8)
                c.drawString(MX + 12.0, ry, str(seg.get("name", seg.get("title", "")))[:11])
                c.setFillColor(HexColor(MUTED))
                c.setFont(self.f_reg, 7.3)
                c.drawString(MX + 114.0, ry, str(seg.get("chapter_range", ""))[:11])
                bx0, max_bw = MX + 174.0, 194.0
                c.setFillColor(HexColor("#E8F3EF"))
                c.roundRect(bx0, ry - 2.0, max_bw, 10.0, 5.0, fill=1, stroke=0)
                c.setFillColor(HexColor(col))
                c.roundRect(bx0, ry - 2.0, max(12.0, max_bw * (cnt / max_cnt)), 10.0, 5.0, fill=1, stroke=0)
                c.setFillColor(HexColor(INK))
                c.setFont(self.f_bold, 7.5)
                c.drawString(bx0 + max_bw + 8.0, ry, f"{cnt} 个")
                c.setFillColor(HexColor(col))
                c.setFont(self.f_bold, 7.4)
                c.drawRightString(MX + CW - 12.0, ry, rating[:12])
            self.y = dy - 14.0

            self._draw_sub_bar("4.2", f"全书叙事段落总览地图（完整 {total_pts} 条逐条情节点见同目录 .md 底料）")
            td_b = ParagraphStyle("tdb4", fontName=self.f_bold, fontSize=8.0, leading=12.0, textColor=HexColor(INK), wordWrap="CJK")
            td_s = ParagraphStyle("tds4", fontName=self.f_reg, fontSize=8.0, leading=12.0, textColor=HexColor(BODY), wordWrap="CJK")
            rows = []
            for idx, seg in enumerate(segs, 1):
                rating = str(seg.get("rating", "必保"))
                c_tag = "#B45309" if ("压缩" in rating or "改写" in rating or "删" in rating) else "#1D7F5F"
                st_r = ParagraphStyle("sr4", fontName=self.f_bold, fontSize=7.8, leading=11.5, textColor=HexColor(c_tag), wordWrap="CJK")
                rows.append([
                    ChineseBodyParagraph(escape(f"段 {idx:02d}\n{seg.get('chapter_range', '')}"), td_b),
                    ChineseBodyParagraph(escape(str(seg.get("name", seg.get("title", "")))), td_b),
                    ChineseBodyParagraph(escape(str(seg.get("summary", ""))), td_s),
                    ChineseBodyParagraph(escape(rating), st_r),
                ])
            self._draw_paginated_table(["段落范围", "段落标题", "核心推进事件摘要", "改编取舍评级"], rows, [58.0, 96.0, 252.0, CW - 406.0])

        self._draw_conclusion_box("本板块情节点节奏结论", str(self.pp.get("section_takeaway") or ""))

    # ------------------------------------------------------------------
    # Chapter 05: 原著名场面清单 (Soft Coral)
    # ------------------------------------------------------------------
    def _draw_ch05(self):
        self._draw_chapter_opener("05", "原著名场面清单")
        theme = THEMES["05"]
        c = self.c
        scenes = self.ks.get("scenes") or self.ks.get("key_scenes") or []
        total_sc = len(scenes)

        # 5.1 Pure-vector emotion distribution bar chart
        if scenes:
            counts: dict[str, int] = {}
            for sc in scenes:
                emo = str(sc.get("emotion_type") or sc.get("emotion") or "核心冲突").strip()
                counts[emo] = counts.get(emo, 0) + 1
            sorted_emos = sorted(counts.items(), key=lambda x: -x[1])[:6]
            self._draw_sub_bar("5.1", f"全书 {total_sc} 个原著名场面情感类型分布（纯矢量统计）")
            row_step = 19.0
            ch = max(72.0, len(sorted_emos) * row_step + 22.0)
            self._ensure_space(ch + 12.0)
            cy = self.y - ch
            c.setFillColor(HexColor("#FFFFFF"))
            c.setStrokeColor(HexColor(theme["border"]))
            c.setLineWidth(0.9)
            c.roundRect(MX, cy, CW, ch, 7.0, fill=1, stroke=1)

            bar_colors = ["#C95443", "#D97706", "#1D6FD1", "#0D8A8F", "#6B52B8", "#1D7F5F"]
            max_cnt = max(sorted_emos[0][1], 1)
            sy = cy + ch - 20.0
            for idx, (emo, cnt) in enumerate(sorted_emos):
                ry = sy - idx * row_step
                pct = round(cnt * 100 / max(total_sc, 1))
                col = bar_colors[idx % len(bar_colors)]
                c.setFillColor(HexColor(INK))
                c.setFont(self.f_bold, 7.9)
                c.drawString(MX + 14.0, ry, emo[:12])
                bx0, max_bw = MX + 124.0, 276.0
                c.setFillColor(HexColor("#F8ECEA"))
                c.roundRect(bx0, ry - 2.0, max_bw, 10.5, 5.2, fill=1, stroke=0)
                c.setFillColor(HexColor(col))
                c.roundRect(bx0, ry - 2.0, max(14.0, max_bw * (cnt / max_cnt)), 10.5, 5.2, fill=1, stroke=0)
                c.setFillColor(HexColor(INK))
                c.setFont(self.f_bold, 7.8)
                c.drawRightString(MX + CW - 14.0, ry, f"{cnt} 场（{pct}%）")
            self.y = cy - 14.0

            # 5.2 Curated Top 8-12 Must-Keep Key Scenes
            featured = [s for s in scenes if s.get("must_keep")] or scenes
            featured = featured[:12]
            self._draw_sub_bar("5.2", f"精选核心必保名场面清单（完整 {total_sc} 场原文摘录见同目录 .md 底料）")
            td_b = ParagraphStyle("tdb5", fontName=self.f_bold, fontSize=8.0, leading=11.8, textColor=HexColor(INK), wordWrap="CJK")
            td_s = ParagraphStyle("tds5", fontName=self.f_reg, fontSize=8.0, leading=11.8, textColor=HexColor(BODY), wordWrap="CJK")
            st_e = ParagraphStyle("ste5", fontName=self.f_bold, fontSize=7.7, leading=11.4, textColor=HexColor(theme["primary"]), wordWrap="CJK")
            rows = [
                [
                    ChineseBodyParagraph(escape(str(s.get("chapter", ""))), td_b),
                    ChineseBodyParagraph(escape(str(s.get("emotion_type") or s.get("emotion") or "")), st_e),
                    ChineseBodyParagraph(escape(str(s.get("name", s.get("title", "")))), td_b),
                    ChineseBodyParagraph(escape(str(s.get("description", s.get("summary", ""))) + (
                        "（原文引文因上游内容检查省略，仅列中性事件梗概。）"
                        if s.get("quote_omitted_reason") == "data_inspection_failed" else ""
                    )), td_s),
                    ChineseBodyParagraph(escape(str(s.get("shoot_tip") or s.get("adaptation_tip") or "")), td_s),
                ]
                for s in featured
            ]
            self._draw_paginated_table(["章节", "情感标签", "名场面标题", "核心画面与事件", "影视化拍摄建议"], rows, [44.0, 52.0, 90.0, 168.0, CW - 354.0])

        self._draw_conclusion_box("本板块名场面开发结论", str(self.ks.get("section_takeaway") or ""))

    # ------------------------------------------------------------------
    # Two-Pass Build for Exact TOC Page Numbers
    # ------------------------------------------------------------------
    def _render_once(self, target: Any, toc_pages: dict[str, int]) -> dict[str, int]:
        self.c = Canvas(target, pagesize=A4, pageCompression=1)
        self.page_num = 0
        self.chapter_pages = {}
        self._draw_cover()
        self._draw_toc_page(toc_pages)
        self._draw_executive_verdict()
        self._draw_ch01()
        self._draw_ch02()
        self._draw_ch03()
        self._draw_ch04()
        self._draw_ch05()
        self.c.showPage()
        self.c.save()
        return dict(self.chapter_pages)

    def build(self, output_pdf: Path) -> tuple[int, dict[str, int]]:
        output_pdf.parent.mkdir(parents=True, exist_ok=True)
        # Pass 1: dry-run in memory to measure exact chapter start pages
        buf = io.BytesIO()
        real_pages = self._render_once(buf, {})
        # Pass 2: final render with exact page numbers baked into CONTENTS
        self._render_once(str(output_pdf), real_pages)
        return self.page_num, real_pages


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate 5-chapter pure-Python editorial PDF report")
    parser.add_argument("work_dir", type=Path, help="Workspace directory containing the 5 core JSON files")
    parser.add_argument("--output", "-o", type=Path, required=True, help="Output PDF path")
    args = parser.parse_args()

    from validate_final import validate_workspace
    errors, _ = validate_workspace(args.work_dir)
    if errors:
        parser.exit(1, "报告数据不完整：\n" + "\n".join(errors) + "\n")

    f_reg, f_bold, f_dt = register_reportlab_cjk_fonts("SkillPDF")
    builder = EditorialPDFBuilder(args.work_dir.resolve(), f_reg, f_bold, f_dt)
    total_pages, chapter_pages = builder.build(args.output.resolve())
    print(f"PDF 生成成功：{args.output.resolve()}（共 {total_pages} 页 | 章节起始页：{chapter_pages}）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
