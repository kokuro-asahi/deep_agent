# -*- coding: utf-8 -*-
"""
影谱电视剧项目评估 · 正式报告渲染器（V2.1 浅色蓝白文件夹标签版）
设计规范：
  - 封面：默认保留深色放映机光束大片封面（配官方白色影谱 Logo）；支持 --cover-style light 切换为清新蓝白文件夹封面
  - 内页：明亮清透的浅色蓝白文件夹标签风格（冰蓝/淡紫蓝柔和底框 ＋ 顶部立体文件夹标签 ＋ 纯白浮层卡片 ＋ 蓝紫渐变表头 ＋ 官方彩色影谱 Logo），耐看、专业、可直接打印上会
输出：
  1. A4 出版级正式 PDF 主报告（约 15 页：封面 ＋ 14 页正文，含 21 项档案、人物关系图、全剧本评估报告、33 项明细附表）
  2. 配套原始工作附卷 .md（完整人物关系梳理表＋供稿范围内逐场剧本剖解表＋公开检索信源留档）
"""
import base64
import html
from pathlib import Path


SKILL_DIR = Path(__file__).resolve().parent.parent
ASSETS_DIR = SKILL_DIR / "assets"
FONTS_DIR = Path("/opt/tv-fonts")


def esc(val) -> str:
    return html.escape(str(val if val is not None else ""))


def load_image_uri(filename: str) -> str:
    p = ASSETS_DIR / filename
    if not p.exists():
        return ""
    b64 = base64.b64encode(p.read_bytes()).decode("ascii")
    return f"data:image/png;base64,{b64}"


COVER_SVG_DARK = """
<svg class="cover-bg-svg" viewBox="0 0 794 1123" xmlns="http://www.w3.org/2000/svg" preserveAspectRatio="xMidYMid slice">
  <defs>
    <radialGradient id="bgSpace" cx="62%" cy="32%" r="78%">
      <stop offset="0%" stop-color="#1A1135"/><stop offset="42%" stop-color="#0B112B"/>
      <stop offset="78%" stop-color="#050817"/><stop offset="100%" stop-color="#03040B"/>
    </radialGradient>
    <radialGradient id="blueAmbient" cx="88%" cy="62%" r="55%">
      <stop offset="0%" stop-color="#1D4ED8" stop-opacity="0.58"/><stop offset="50%" stop-color="#1E1B4B" stop-opacity="0.28"/>
      <stop offset="100%" stop-color="#040712" stop-opacity="0"/>
    </radialGradient>
    <linearGradient id="beamMain" x1="76%" y1="18%" x2="12%" y2="88%">
      <stop offset="0%" stop-color="#FFF0F5" stop-opacity="0.95"/><stop offset="14%" stop-color="#FF6B9D" stop-opacity="0.82"/>
      <stop offset="40%" stop-color="#E11D48" stop-opacity="0.62"/><stop offset="68%" stop-color="#9333EA" stop-opacity="0.34"/>
      <stop offset="92%" stop-color="#1D4ED8" stop-opacity="0.14"/><stop offset="100%" stop-color="#060A18" stop-opacity="0"/>
    </linearGradient>
    <linearGradient id="beamEdge" x1="74%" y1="20%" x2="48%" y2="95%">
      <stop offset="0%" stop-color="#E0E7FF" stop-opacity="0.72"/><stop offset="28%" stop-color="#A855F7" stop-opacity="0.46"/>
      <stop offset="65%" stop-color="#3B82F6" stop-opacity="0.26"/><stop offset="100%" stop-color="#050814" stop-opacity="0"/>
    </linearGradient>
    <radialGradient id="lensCore" cx="50%" cy="50%" r="50%">
      <stop offset="0%" stop-color="#FFFFFF" stop-opacity="1"/><stop offset="32%" stop-color="#FFD1DC" stop-opacity="0.92"/>
      <stop offset="65%" stop-color="#F43F5E" stop-opacity="0.55"/><stop offset="100%" stop-color="#4F46E5" stop-opacity="0"/>
    </radialGradient>
    <linearGradient id="bodyGrad" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="#C7D2FE" stop-opacity="0.92"/><stop offset="26%" stop-color="#6366F1" stop-opacity="0.75"/>
      <stop offset="60%" stop-color="#1E293B" stop-opacity="0.95"/><stop offset="100%" stop-color="#0B1120" stop-opacity="1"/>
    </linearGradient>
    <pattern id="grillDots" width="8" height="8" patternUnits="userSpaceOnUse" patternTransform="rotate(28)">
      <circle cx="3" cy="3" r="1.35" fill="#0B1020" fill-opacity="0.55"/>
    </pattern>
    <filter id="blurBig" x="-30%" y="-30%" width="160%" height="160%"><feGaussianBlur stdDeviation="28"/></filter>
    <filter id="blurMed" x="-20%" y="-20%" width="140%" height="140%"><feGaussianBlur stdDeviation="11"/></filter>
    <filter id="blurSm" x="-20%" y="-20%" width="140%" height="140%"><feGaussianBlur stdDeviation="3.5"/></filter>
    <linearGradient id="shadowGrad" x1="56%" y1="45%" x2="26%" y2="76%">
      <stop offset="0%" stop-color="#120618" stop-opacity="0.88"/><stop offset="58%" stop-color="#1C0922" stop-opacity="0.52"/>
      <stop offset="100%" stop-color="#160720" stop-opacity="0"/>
    </linearGradient>
    <linearGradient id="bottomScrim" x1="0%" y1="62%" x2="0%" y2="100%">
      <stop offset="0%" stop-color="#050712" stop-opacity="0"/><stop offset="55%" stop-color="#050712" stop-opacity="0.62"/>
      <stop offset="100%" stop-color="#04050C" stop-opacity="0.92"/>
    </linearGradient>
  </defs>
  <rect width="794" height="1123" fill="url(#bgSpace)"/>
  <rect width="794" height="1123" fill="url(#blueAmbient)"/>
  <polygon points="560,170 675,268 620,1123 -120,1123 -120,660" fill="url(#beamMain)" filter="url(#blurBig)" opacity="0.92"/>
  <polygon points="595,210 700,305 794,1080 340,1123" fill="url(#beamEdge)" filter="url(#blurBig)" opacity="0.72"/>
  <polygon points="562,185 654,262 395,1123 -40,950" fill="url(#beamMain)" filter="url(#blurMed)" opacity="0.82"/>
  <ellipse cx="430" cy="485" rx="185" ry="130" transform="rotate(-38 430 485)" fill="#FF5C8D" opacity="0.22" filter="url(#blurBig)"/>
  <g transform="translate(500, -40) rotate(28)">
    <rect x="-12" y="128" width="460" height="44" rx="22" fill="#818CF8" opacity="0.42" filter="url(#blurMed)"/>
    <rect x="0" y="0" width="450" height="230" rx="56" fill="url(#bodyGrad)" stroke="#C7D2FE" stroke-opacity="0.35" stroke-width="2"/>
    <rect x="18" y="138" width="415" height="78" rx="34" fill="url(#grillDots)"/>
    <path d="M 48,14 L 402,14" stroke="#E0E7FF" stroke-opacity="0.45" stroke-width="2" stroke-linecap="round"/>
    <g transform="translate(152, 74)">
      <ellipse cx="0" cy="0" rx="76" ry="52" fill="#090D1A" stroke="#A5B4FC" stroke-opacity="0.65" stroke-width="3"/>
      <ellipse cx="0" cy="0" rx="60" ry="40" fill="#1E1B4B" stroke="#F472B6" stroke-opacity="0.55" stroke-width="2"/>
      <ellipse cx="0" cy="0" rx="44" ry="29" fill="url(#lensCore)"/>
      <ellipse cx="-14" cy="-8" rx="15" ry="8" fill="#FFFFFF" opacity="0.88" filter="url(#blurSm)"/>
    </g>
  </g>
  <polygon points="434,468 456,478 398,556 355,546 198,742 152,690 342,508 386,496" fill="url(#shadowGrad)" filter="url(#blurSm)"/>
  <g transform="translate(444, 456)">
    <ellipse cx="0" cy="0" rx="24" ry="20" fill="#FFF1F2" opacity="0.42" filter="url(#blurMed)"/>
    <path d="M -13,-4 C -15,-14 14,-14 13,-2 C 15,8 10,20 4,24 L -5,24 C -11,19 -14,7 -13,-4 Z" fill="#F8FAFC"/>
    <path d="M -11,2 C -8,10 6,12 11,3 L 6,24 L -6,24 Z" fill="#31102A" opacity="0.72"/>
    <circle cx="0" cy="-7" r="7.5" fill="#1F0B1E"/>
    <path d="M -4,-11 A 6.5,6.5 0 0,1 5,-9" fill="none" stroke="#FFF1F2" stroke-width="2" stroke-linecap="round"/>
  </g>
  <g fill="#FFE4E6" opacity="0.45">
    <circle cx="515" cy="290" r="1.6"/><circle cx="482" cy="340" r="1.1"/><circle cx="388" cy="405" r="1.4"/>
    <circle cx="322" cy="512" r="1.2"/><circle cx="540" cy="395" r="1.0"/><circle cx="268" cy="600" r="1.5"/><circle cx="495" cy="520" r="1.1"/>
  </g>
  <rect width="794" height="1123" fill="url(#bottomScrim)"/>
</svg>
"""


def gate_dot(gate: str) -> str:
    return {"green": "🟢", "yellow": "🟡", "red": "🔴"}.get(gate.lower(), "🟡")


def rating_class(r: str) -> str:
    if any(k in r for k in ("优", "强", "过关", "必删")):
        return "grade-high"
    if any(k in r for k in ("偏弱", "受限", "缺", "降级", "缺失")):
        return "grade-low"
    return "grade-mid"


def auto_layout_nodes(nodes):
    if all("x" in n and "y" in n for n in nodes):
        return {n["id"]: n for n in nodes}
    tiers = {"core": [], "main": [], "outer": []}
    for n in nodes:
        tiers.get(n.get("tier", "main"), tiers["main"]).append(n)

    def place_row(lst, y):
        cnt = len(lst)
        if not cnt:
            return
        span = 540
        start = 360 - span / 2
        for idx, n in enumerate(lst):
            n["x"] = 360 if cnt == 1 else round(start + span * idx / (cnt - 1))
            n["y"] = y

    place_row(tiers["core"], 215)
    half = (len(tiers["main"]) + 1) // 2
    place_row(tiers["main"][:half], 74)
    place_row(tiers["main"][half:], 305)
    place_row(tiers["outer"], 404)
    return {n["id"]: n for n in nodes}


def build_rel_svg_light(cmap: dict) -> str:
    """Crisp light-mode Periwinkle Blue + Ice Aqua relationship SVG."""
    nodes_list = [dict(n) for n in cmap.get("nodes", [])]
    node_map = auto_layout_nodes(nodes_list)
    edges = cmap.get("edges", [])

    lines = [
        '<svg viewBox="0 0 720 450" width="100%" height="100%" xmlns="http://www.w3.org/2000/svg">',
        '<defs>',
        '<linearGradient id="coreBlue" x1="0%" y1="0%" x2="100%" y2="100%">'
        '<stop offset="0%" stop-color="#6B86F2"/><stop offset="100%" stop-color="#5B74E8"/></linearGradient>',
        '<filter id="cardShadow" x="-10%" y="-10%" width="120%" height="125%">'
        '<feDropShadow dx="0" dy="3" stdDeviation="3.5" flood-color="#536EDB" flood-opacity="0.18"/></filter>',
        '</defs>',
        '<rect x="0" y="0" width="720" height="450" rx="12" fill="#F5F8FF"/>',
    ]
    for e in edges:
        n1, n2 = node_map[e["src"]], node_map[e["dst"]]
        pri = bool(e.get("primary"))
        stroke = "#7B93F2" if pri else "#BDD0F8"
        sw = "1.6" if pri else "1.15"
        lines.append(f'<line x1="{esc(n1["x"])}" y1="{esc(n1["y"])}" x2="{esc(n2["x"])}" y2="{esc(n2["y"])}" stroke="{stroke}" stroke-width="{sw}"/>')

    for n in nodes_list:
        x, y, name, sub, tier = n["x"], n["y"], esc(n["name"]), esc(n.get("sub", "")), n.get("tier", "main")
        if tier == "core":
            w, h = 132, 44
            lines.append(
                f'<rect x="{x-w/2}" y="{y-h/2}" width="{w}" height="{h}" rx="10" '
                f'fill="url(#coreBlue)" filter="url(#cardShadow)"/>'
            )
            lines.append(f'<text x="{x}" y="{y-3}" text-anchor="middle" fill="#FFFFFF" font-size="13.5" font-weight="700">{name}</text>')
            lines.append(f'<text x="{x}" y="{y+13}" text-anchor="middle" fill="#E3EAFF" font-size="8.6">{sub}</text>')
        elif tier == "main":
            w, h = 106, 38
            lines.append(f'<rect x="{x-w/2}" y="{y-h/2}" width="{w}" height="{h}" rx="9" fill="#FFFFFF" stroke="#B7C8F6" stroke-width="1.25"/>')
            lines.append(f'<text x="{x}" y="{y-2}" text-anchor="middle" fill="#23283B" font-size="12" font-weight="700">{name}</text>')
            lines.append(f'<text x="{x}" y="{y+12}" text-anchor="middle" fill="#6E7896" font-size="8.4">{sub}</text>')
        else:
            w, h = 104, 34
            lines.append(f'<rect x="{x-w/2}" y="{y-h/2}" width="{w}" height="{h}" rx="8" fill="#EBF7FC" stroke="#99D4EA" stroke-width="1.1" stroke-dasharray="3 2"/>')
            lines.append(f'<text x="{x}" y="{y-1}" text-anchor="middle" fill="#27364F" font-size="11" font-weight="700">{name}</text>')
            lines.append(f'<text x="{x}" y="{y+11}" text-anchor="middle" fill="#5D7D96" font-size="8">{sub}</text>')

    for e in edges:
        n1, n2 = node_map[e["src"]], node_map[e["dst"]]
        lx = e.get("lx", (n1["x"] + n2["x"]) / 2)
        ly = e.get("ly", (n1["y"] + n2["y"]) / 2)
        lt, lb = esc(e.get("top", "")), esc(e.get("bot", ""))
        pri = bool(e.get("primary"))
        pw = min(max(max(len(e.get("top", "")) * 8.5, len(e.get("bot", "")) * 7.4) + 18, 112), 148)
        ph = 27
        bdr = "#8EA4F4" if pri else "#D3DFFA"
        top_fill = "#425CD6" if pri else "#33415C"
        lines.append(f'<rect x="{lx-pw/2:.1f}" y="{ly-ph/2:.1f}" width="{pw:.1f}" height="{ph}" rx="6" fill="#FFFFFF" fill-opacity="0.96" stroke="{bdr}" stroke-width="0.95"/>')
        lines.append(f'<text x="{lx}" y="{ly-2.5:.1f}" text-anchor="middle" fill="{top_fill}" font-size="8.4" font-weight="700">{lt}</text>')
        lines.append(f'<text x="{lx}" y="{ly+8.8:.1f}" text-anchor="middle" fill="#66708A" font-size="7.4">{lb}</text>')

    lines.append('</svg>')
    return "\n".join(lines)


def render_grouped_appendix_rows(rows: list) -> str:
    out = []
    i = 0
    while i < len(rows):
        grp = rows[i].get("group", "")
        span = 1
        while i + span < len(rows) and rows[i + span].get("group", "") == grp:
            span += 1
        for k in range(span):
            r = rows[i + k]
            rc = rating_class(r.get("rating", ""))
            g_td = f'<td rowspan="{span}" class="grp-td"><b>{esc(grp)}</b></td>' if k == 0 else ""
            out.append(
                f'<tr>{g_td}'
                f'<td><b>{esc(r.get("item", ""))}</b></td>'
                f'<td class="{rc}">{esc(r.get("rating", ""))}</td>'
                f'<td>{esc(r.get("analysis", ""))}</td></tr>'
            )
        i += span
    return "\n".join(out)


def render_bullets(items: list) -> str:
    return "\n".join(f'<li><b>{esc(it["head"])}：</b>{esc(it["body"])}</li>' for it in items)


def render_folder_page(
    part_idx: int,
    part_label: str,
    title: str,
    meta_right: str,
    body_html: str,
    page_num: int,
    total_pages: int,
    logo_color_uri: str,
) -> str:
    """Wrap an inner page in the signature Light Blue-White Folder Tab Shell."""
    tabs = [
        (1, "一 · 项目档案"),
        (2, "二 · 综合评估报告"),
        (3, "三 · 33 项明细底表"),
    ]
    tab_html = []
    for tid, tlabel in tabs:
        if tid == part_idx:
            tab_html.append(f'<div class="ftab active"><span class="ftab-dot"></span>{tlabel}</div>')
        elif tid == 2:
            tab_html.append(f'<div class="ftab aqua">{tlabel}</div>')
        else:
            tab_html.append(f'<div class="ftab blue">{tlabel}</div>')

    logo_img = f'<img src="{logo_color_uri}" class="foot-logo" alt="影谱"/>' if logo_color_uri else ""
    sep = '<span class="foot-sep"></span>' if logo_color_uri else ""
    meta_html = f'<div class="pg-meta">{meta_right}</div>' if meta_right else ""

    return f"""
<section class="page light-page">
  <div class="folder-shell">
    <div class="folder-tabs">
      {"".join(tab_html)}
    </div>
    <div class="sheet">
      <div class="pg-head">
        <div class="pg-title">{esc(title)}</div>
        {meta_html}
      </div>
      <div class="content">
        {body_html}
      </div>
      <div class="pg-foot">
        <div class="foot-left">{logo_img}{sep}<span>{esc(part_label)}</span></div>
        <span class="foot-right">{page_num:02d} / {total_pages:02d}</span>
      </div>
    </div>
  </div>
</section>"""


def render_html(data: dict, cover_style: str = "dark") -> str:
    font_reg = (FONTS_DIR / "NotoSansSC-Regular.ttf").resolve().as_uri()
    font_bold = (FONTS_DIR / "NotoSansSC-Bold.ttf").resolve().as_uri()
    font_disp = (FONTS_DIR / "DingTalk-JinBuTi.ttf").resolve().as_uri()
    logo_white_uri = load_image_uri("yingpu-logo.png")
    logo_color_uri = load_image_uri("yingpu-logo-color.png") or logo_white_uri

    m = data["meta"]
    v = data["verdict"]
    bi = data["basic_info"]
    bi_1_10 = [x for x in bi if x["idx"] <= 10]
    bi_11_13 = [x for x in bi if 11 <= x["idx"] <= 13]
    bi_14_21 = [x for x in bi if x["idx"] >= 14]
    cmap = data["character_map"]
    persp = data["perspectives"]
    ov = data["overview_report"]
    at = data["appendix_tables"]
    sc = v["scores"]
    total_inner = 14
    gdot = gate_dot(v["policy_gate"])

    # Cover HTML (dark cinema projector default; light folder cover optional)
    if cover_style == "light":
        cover_logo = f'<img src="{logo_color_uri}" class="lc-logo" alt="影谱"/>' if logo_color_uri else ""
        cover_html = f"""
<section class="page light-page">
  <div class="folder-shell">
    <div class="folder-tabs">
      <div class="ftab active">{cover_logo}</div>
      <div class="ftab aqua">电视剧项目评估</div>
      <div class="ftab blue">影谱评估体系 · V2.0</div>
    </div>
    <div class="sheet cover-light-sheet">
      <div class="lc-top-pill">{esc(m["sample_scope"])}</div>
      <div class="lc-mid">
        <div class="lc-kicker">电视剧项目与剧本综合评估报告</div>
        <h1 class="lc-title">{esc(m["title"])}</h1>
        <div class="lc-sub">{esc(m["subtitle"])}</div>
        <div class="lc-verdict-box">
          <div class="lcv-item"><div class="lcv-k">综合定档</div><div class="lcv-v">{esc(v["grade"])}</div></div>
          <div class="lcv-sep"></div>
          <div class="lcv-item"><div class="lcv-k">综合得分</div><div class="lcv-v blue">{esc(v["total_score"])} <span style="font-size:14px;color:#7C86A2;">/ 100</span></div></div>
          <div class="lcv-sep"></div>
          <div class="lcv-item"><div class="lcv-k">合规与推进结论</div><div class="lcv-v sm">{gdot} {esc(v["policy_label"])}</div></div>
        </div>
      </div>
      <div class="lc-foot">{esc(m["basis_line"])}</div>
    </div>
  </div>
</section>"""
    else:
        cover_logo_html = (
            f'<img src="{logo_white_uri}" class="cover-logo" alt="影谱"/><span class="cover-brand-sep"></span>'
            if logo_white_uri else '<div class="brand-dot"></div>'
        )
        cover_html = f"""
<section class="page cover-page">
  {COVER_SVG_DARK}
  <div class="cover-top-brand">
    {cover_logo_html}
    <div class="brand-text">电视剧项目评估</div>
  </div>
  <div class="cover-bottom">
    <div class="cover-kicker">电视剧项目与剧本综合评估报告</div>
    <h1 class="cover-title">{esc(m["title"])}</h1>
    <div class="cover-sub">{esc(m["subtitle"])}</div>
    <div class="cover-verdict-row">
      <span class="cv-grade">{esc(v["grade"])}</span>
      <span class="cv-sep"></span>
      <span class="cv-score">{esc(v["total_score"])} / 100 分</span>
      <span class="cv-sep"></span>
      <span class="cv-gate">{gdot} {esc(v["policy_label"])}</span>
    </div>
    <div class="cover-meta-line">{esc(m["basis_line"])}</div>
  </div>
</section>"""

    # Build inner page bodies
    rows_1_10 = "\n".join(f'<tr><td><b>{esc(x["idx"])}. {esc(x["label"])}</b></td><td>{esc(x["value"])}</td></tr>' for x in bi_1_10)
    rows_11_13 = "\n".join(f'<tr><td style="width:18%;"><b>{esc(x["idx"])}. {esc(x["label"])}</b></td><td>{esc(x["value"])}</td></tr>' for x in bi_11_13)
    rows_14_21 = "\n".join(f'<tr><td style="width:18%;"><b>{esc(x["idx"])}. {esc(x["label"])}</b></td><td>{esc(x["value"])}</td></tr>' for x in bi_14_21)

    p01_body = f"""
    <div class="box-aqua" style="padding:9px 13px;">
      <div style="font-size:9.5px;color:#2E435A;line-height:1.54;"><b>评估范围说明：</b>{esc(m["sample_note"])}</div>
    </div>
    <div class="box-white">
      <div class="sec-label"><span>一、基础资料（第 1–10 项）</span></div>
      <table class="ltable">
        <thead><tr><th style="width:18%;">项目</th><th>采集内容</th></tr></thead>
        <tbody>{rows_1_10}</tbody>
      </table>
    </div>
    <div class="box-ice">
      <div class="sec-label"><span>二、故事核心定位（第 11–13 项）</span></div>
      <table class="ltable plain"><tbody>{rows_11_13}</tbody></table>
    </div>"""

    p02_body = f"""
    <div class="box-white">
      <div class="sec-label"><span>三、剧作骨架速查（第 14–21 项）</span></div>
      <table class="ltable">
        <thead><tr><th style="width:18%;">项目</th><th>具体情况与剧本依据</th></tr></thead>
        <tbody>{rows_14_21}</tbody>
      </table>
    </div>"""

    hl_cards = "\n".join(
        f'<div class="{"box-aqua" if idx == 1 else "box-ice"}">'
        f'<div class="sec-label"><span>{esc(h["tag"])}</span></div>'
        f'<div class="sec-title">{esc(h["title"])}</div>'
        f'<div class="prose" style="font-size:9.5px;line-height:1.52;">{esc(h["body"])}</div>'
        f'</div>'
        for idx, h in enumerate(cmap.get("highlights", []))
    )
    p03_body = f"""
    <div class="box-white" style="padding:10px 12px;">
      <div class="sec-label" style="margin-bottom:6px;">
        <span>核心人物关系网</span>
        <span class="muted">{esc(cmap.get("legend",""))}</span>
      </div>
      <div style="width:100%;height:426px;">{build_rel_svg_light(cmap)}</div>
    </div>
    <div class="g3">{hl_cards}</div>"""

    score_bars_html = "\n".join([
        f'<div class="bar-row"><div class="bar-meta"><span><b>{lbl}</b> <span class="muted">（{esc(obj["note"])}）</span></span>'
        f'<span class="bar-val"><b>{esc(obj["score"])}</b> / {esc(obj["max"])}</span></div>'
        f'<div class="bar-track"><div class="bar-fill" style="width:{round(obj["score"]/obj["max"]*100,1)}%;"></div></div></div>'
        for lbl, obj in [
            ("1. IP 及题材附加值", sc["ip"]),
            ("2. 故事特质与产品特征", sc["story"]),
            ("3. 人物体系及其价值", sc["char"]),
            ("4. 剧情结构与节奏", sc["struct"]),
        ]
    ])

    p04_body = f"""
    <div class="box-ice" style="padding:14px 16px;">
      <div style="display:grid;grid-template-columns:1.08fr 1.65fr;gap:18px;align-items:center;">
        <div style="border-right:1px solid #D5E0FA;padding-right:16px;">
          <div class="sec-label" style="margin-bottom:4px;"><span>综合终审打分</span><span class="pill-blue">{esc(v["grade"])}</span></div>
          <div style="display:flex;align-items:baseline;gap:8px;margin:2px 0 6px;">
            <span class="big-score">{esc(v["total_score"])}</span>
            <span style="font-size:13px;color:#6E7896;">/ 100 分</span>
          </div>
          <div style="font-size:11.6px;color:#22283A;font-family:'BodyBold';margin-bottom:5px;">{gdot} {esc(v["policy_label"])}</div>
          <div style="font-size:9.1px;color:#5D6782;line-height:1.5;">{esc(v["score_note"])}</div>
        </div>
        <div>
          <div class="sec-label" style="margin-bottom:8px;"><span>四大板块得分</span><span>满分 100 分</span></div>
          {score_bars_html}
        </div>
      </div>
    </div>
    <div class="box-aqua" style="padding:12px 15px;">
      <div class="sec-label"><span>综合结论</span><span>修改定性：{esc(v["revision_mode"])}</span></div>
      <div class="prose" style="font-size:10.3px;color:#232A3E;line-height:1.66;">{esc(v["overall_summary"])}</div>
    </div>
    <div class="g2">
      <div class="box-white">
        <div class="sec-label"><span>观众视角</span><span>核心看点与流失风险</span></div>
        <div class="sec-title">核心追看理由</div>
        <ul class="blist" style="margin-bottom:9px;">{render_bullets(persp["audience_pros"])}</ul>
        <div class="sec-title">主要流失风险</div>
        <ul class="blist aqua">{render_bullets(persp["audience_risks"])}</ul>
      </div>
      <div class="box-white">
        <div class="sec-label"><span>平台视角</span><span>采买价值与过会顾虑</span></div>
        <div class="sec-title">平台采买价值</div>
        <ul class="blist" style="margin-bottom:9px;">{render_bullets(persp["platform_pros"])}</ul>
        <div class="sec-title">总编室与招商顾虑</div>
        <ul class="blist aqua">{render_bullets(persp["platform_risks"])}</ul>
      </div>
    </div>"""

    story_paras = "\n".join(f'<p class="prose">{esc(p)}</p>' for p in ov["story_review"]["paragraphs"])
    char_paras = "\n".join(f'<p class="prose">{esc(p)}</p>' for p in ov["char_review"]["paragraphs"])
    pass_cnt = sum(1 for b in ov["benchmarks_10"] if b["status"] == "过关")
    weak_cnt = sum(1 for b in ov["benchmarks_10"] if b["status"] == "偏弱")
    miss_cnt = sum(1 for b in ov["benchmarks_10"] if b["status"] == "缺失")
    b10_summary = f'{pass_cnt} 项过关 · {weak_cnt} 项偏弱' + (f' · {miss_cnt} 项缺失' if miss_cnt else '')
    b10_rows = "\n".join(
        f'<tr><td><b>{esc(b["item"])}</b></td><td class="{rating_class(b["status"])}">{esc(b["status"])}</td><td>{esc(b["note"])}</td></tr>'
        for b in ov["benchmarks_10"]
    )
    p05_body = f"""
    <div class="g2">
      <div class="box-ice">
        <div class="sec-label"><span>故事与产品特征总评</span><span class="pill-blue">{sc["story"]["score"]} / 30 分</span></div>
        <div class="sec-title">{esc(ov["story_review"]["headline"])}</div>
        {story_paras}
      </div>
      <div class="box-aqua">
        <div class="sec-label"><span>人物体系总评</span><span class="pill-aqua">{sc["char"]["score"]} / 30 分</span></div>
        <div class="sec-title">{esc(ov["char_review"]["headline"])}</div>
        {char_paras}
      </div>
    </div>
    <div class="box-white" style="padding:10px 12px;">
      <div class="sec-label"><span>好剧本 10 条基本标准对照（横向参考，不另加分）</span><span><b>{b10_summary}</b></span></div>
      <table class="ltable compact">
        <thead><tr><th style="width:27%;">标准项</th><th style="width:10%;">判定</th><th>核验说明</th></tr></thead>
        <tbody>{b10_rows}</tbody>
      </table>
    </div>"""

    ep_rows = "\n".join(
        f'<tr><td><b>{esc(e["ep"])}</b><br><span class="muted">{esc(e.get("title",""))}</span></td>'
        f'<td>{esc(e["summary"])}</td><td>{esc(e["rhythm"])}</td></tr>'
        for e in ov["episodes"]
    )
    p06_body = f"""
    <div class="g2">
      <div class="box-ice">
        <div class="sec-label"><span>结构与节奏长板</span></div>
        <ul class="blist">{render_bullets(ov["struct_pros"])}</ul>
      </div>
      <div class="box-aqua">
        <div class="sec-label"><span>主要短板与扣分项</span></div>
        <ul class="blist aqua">{render_bullets(ov["struct_cons"])}</ul>
      </div>
    </div>
    <div class="box-white" style="padding:10px 12px;">
      <div class="sec-label"><span>分集故事与节奏概览</span><span>共 {len(ov["episodes"])} 集</span></div>
      <table class="ltable compact">
        <thead><tr><th style="width:15%;">集数与标题</th><th style="width:48%;">本集主要事件</th><th style="width:37%;">节奏简评</th></tr></thead>
        <tbody>{ep_rows}</tbody>
      </table>
    </div>"""

    comp_rows = "\n".join(
        f'<tr><td><b>{esc(c["name"])}</b><br><span class="muted">{esc(c.get("year",""))}</span></td>'
        f'<td>{esc(c["platform"])}</td><td>{esc(c["performance"])}</td><td>{esc(c["takeaway"])}</td></tr>'
        for c in ov["comps"]
    )
    policy_win_html = "<br>".join(map(esc, ov["policy_window"]))
    p07_body = f"""
    <div class="box-white" style="padding:10px 12px;">
      <div class="sec-label"><span>近 2–3 年同赛道公开竞品对照</span><span>{esc(ov.get("market_temp",""))}</span></div>
      <table class="ltable compact">
        <thead><tr><th style="width:18%;">对标剧（年份）</th><th style="width:15%;">平台与体量</th><th style="width:24%;">公开市场表现</th><th style="width:43%;">参考启发</th></tr></thead>
        <tbody>{comp_rows}</tbody>
      </table>
    </div>
    <div class="box-aqua" style="padding:10px 14px;">
      <div class="sec-label"><span>政策与投放窗口分析</span></div>
      <div class="prose" style="font-size:9.6px;line-height:1.56;">{policy_win_html}</div>
    </div>
    <div class="g2">
      <div class="box-ice">
        <div class="sec-label"><span>项目优势</span><span class="pill-blue">S</span></div>
        <ul class="blist" style="margin-bottom:8px;">{render_bullets(ov["swot"]["s"])}</ul>
        <div class="sec-label" style="margin-top:4px;"><span>外部机会</span><span class="pill-aqua">O</span></div>
        <ul class="blist aqua">{render_bullets(ov["swot"]["o"])}</ul>
      </div>
      <div class="box-white">
        <div class="sec-label"><span>项目劣势</span><span class="pill-blue">W</span></div>
        <ul class="blist" style="margin-bottom:8px;">{render_bullets(ov["swot"]["w"])}</ul>
        <div class="sec-label" style="margin-top:4px;"><span>潜在风险</span><span class="pill-aqua">T</span></div>
        <ul class="blist aqua">{render_bullets(ov["swot"]["t"])}</ul>
      </div>
    </div>"""

    comp_paras = "<br>".join(map(esc, ov["compliance"]["paragraphs"]))
    comp_items = "\n".join(
        f'<tr><td><b>{esc(ci["category"])}</b></td><td>{esc(ci["location"])}</td>'
        f'<td class="{rating_class(ci["severity"])}">{esc(ci["severity"])}</td><td>{esc(ci["solution"])}</td></tr>'
        for ci in ov["compliance"].get("items", [])
    )
    p08_body = f"""
    <div class="box-ice" style="padding:13px 15px;">
      <div class="sec-label"><span>合规核查核心判断</span><span class="pill-blue">{esc(ov["compliance"]["badge"])}</span></div>
      <div class="prose" style="font-size:10.1px;line-height:1.66;">{comp_paras}</div>
    </div>
    <div class="box-white" style="padding:10px 12px;">
      <div class="sec-label"><span>需前置处理的风险清单（按集场定位）</span></div>
      <table class="ltable">
        <thead><tr><th style="width:17%;">风险类型</th><th style="width:35%;">原文位置与内容</th><th style="width:12%;">风险级别</th><th style="width:36%;">修改与化解思路</th></tr></thead>
        <tbody>{comp_items}</tbody>
      </table>
    </div>"""

    rev = ov["revisions"]
    demos_html = "\n".join(
        f'<div style="margin-bottom:6px;">'
        f'<div style="font-size:9.3px;color:#252B3F;font-family:\'BodyBold\';">{esc(d["title"])}</div>'
        f'<div class="diff-row">'
        f'<div class="diff-old"><b>原稿：</b>{esc(d["before"])}</div>'
        f'<div class="diff-arr">→</div>'
        f'<div class="diff-new"><b>改法：</b>{esc(d["after"])}</div>'
        f'</div></div>'
        for d in rev.get("demos", [])
    )
    batch3_html = "\n".join(
        f'<div class="b3-cell"><b>{esc(b3["title"])}</b><br>{esc(b3["body"])}</div>'
        for b3 in rev.get("batch3", [])
    )
    p09_body = f"""
    <div class="box-white">
      <div class="sec-label"><span>第一批必改：过审与舆情止血（开机前必改）</span><span class="pill-blue">改写示范</span></div>
      <div class="prose" style="font-size:9.6px;margin-bottom:6px;">{esc(rev["batch1_intro"])}</div>
      {demos_html}
    </div>
    <div class="box-ice">
      <div class="sec-label"><span>第二批重点改：补齐看点与节奏打磨</span></div>
      <ul class="blist">{render_bullets(rev["batch2"])}</ul>
    </div>
    <div class="box-aqua">
      <div class="sec-label"><span>第三批顺手修：细节穿帮与语境润色</span></div>
      <div class="g3">{batch3_html}</div>
    </div>"""

    ns = ov["next_steps"]
    mat_html = "\n".join(
        f'<div class="chk-row"><div class="chk-num">{idx}</div><div>'
        f'<div style="font-size:10px;color:#22283A;font-family:\'BodyBold\';margin-bottom:2px;">{esc(it["title"])}</div>'
        f'<div style="font-size:9.2px;color:#525C75;line-height:1.46;">{esc(it["body"])}</div>'
        f'</div></div>'
        for idx, it in enumerate(ns["materials"], 1)
    )
    off_html = "\n".join(
        f'<div class="chk-row aqua"><div class="chk-num aqua">{idx}</div><div>'
        f'<div style="font-size:10px;color:#22283A;font-family:\'BodyBold\';margin-bottom:2px;">{esc(it["title"])}</div>'
        f'<div style="font-size:9.2px;color:#525C75;line-height:1.46;">{esc(it["body"])}</div>'
        f'</div></div>'
        for idx, it in enumerate(ns["offline"], 1)
    )
    p10_body = f"""
    <div class="g2">
      <div class="box-white">
        <div class="sec-label"><span>一、需项目方补充提交的材料</span><span>立项复核前</span></div>
        {mat_html}
      </div>
      <div class="box-white">
        <div class="sec-label"><span>二、需制片与商务线下核实事项</span><span>按先后顺序</span></div>
        {off_html}
      </div>
    </div>
    <div class="box-ice" style="padding:12px 15px;">
      <div class="sec-label" style="margin-bottom:4px;"><span>终审收口建议</span></div>
      <div class="prose" style="font-size:10.3px;color:#22283A;line-height:1.62;">{esc(v["closing_summary"])}</div>
    </div>"""

    def make_appendix(num: int, title: str, key: str, item_range: str, compact: bool = False) -> str:
        tbl = at[key]
        cls = "ltable compact" if compact else "ltable"
        w1, w2, w3 = ("12%", "14%", "8%") if compact else ("14%", "15%", "10%")
        body = f"""
        <div class="box-white" style="padding:10px 12px;">
          <div class="sec-label"><span>逐项评估明细（{esc(item_range)}）</span><span>{esc(tbl.get("grade_note",""))}</span></div>
          <table class="{cls}">
            <thead><tr><th style="width:{w1};">大类</th><th style="width:{w2};">细项</th><th style="width:{w3};">定性</th><th>评估分析与剧本依据</th></tr></thead>
            <tbody>{render_grouped_appendix_rows(tbl["rows"])}</tbody>
          </table>
        </div>
        <div class="box-ice" style="padding:11px 14px;">
          <div class="sec-label" style="margin-bottom:4px;"><span>板块综合评语</span><span class="pill-blue">{esc(tbl["score"])} / {esc(tbl["max"])} 分</span></div>
          <div class="prose" style="font-size:9.6px;line-height:1.56;">{esc(tbl["summary"])}</div>
        </div>"""
        return render_folder_page(
            3, "第三部分 · 评估依据与明细底表", title,
            f'满分 {esc(tbl["max"])} 分 · 实得 <b>{esc(tbl["score"])}</b> 分',
            body, num, total_inner, logo_color_uri
        )

    pages_html = "\n".join([
        cover_html,
        render_folder_page(1, "第一部分 · 项目档案", "项目基本信息及数据表（1 / 2）", esc(m["sample_scope"]), p01_body, 1, total_inner, logo_color_uri),
        render_folder_page(1, "第一部分 · 项目档案", "项目基本信息及数据表（2 / 2）", "", p02_body, 2, total_inner, logo_color_uri),
        render_folder_page(1, "第一部分 · 项目档案", "核心人物关系图与人物格局", f'{len(cmap.get("nodes",[]))} 位核心人物 · {len(cmap.get("edges",[]))} 组关系', p03_body, 3, total_inner, logo_color_uri),
        render_folder_page(2, "第二部分 · 全剧本综合评估报告", "一、总评与拍板结论", f'{esc(v["grade"])} · <b>{esc(v["total_score"])}</b> / 100 分', p04_body, 4, total_inner, logo_color_uri),
        render_folder_page(2, "第二部分 · 全剧本综合评估报告", "二、故事与人物总评", f'故事 {sc["story"]["score"]}/30 · 人物 {sc["char"]["score"]}/30', p05_body, 5, total_inner, logo_color_uri),
        render_folder_page(2, "第二部分 · 全剧本综合评估报告", "三、结构节奏总评与分集概览", f'剧情结构 {sc["struct"]["score"]} / 30 分', p06_body, 6, total_inner, logo_color_uri),
        render_folder_page(2, "第二部分 · 全剧本综合评估报告", "四、市场环境、同赛道竞品与优劣势", f'IP 与题材附加值 {sc["ip"]["score"]} / 10 分', p07_body, 7, total_inner, logo_color_uri),
        render_folder_page(2, "第二部分 · 全剧本综合评估报告", "五、过审风险专项说明", f'{gdot} {esc(v["policy_label"])}', p08_body, 8, total_inner, logo_color_uri),
        render_folder_page(2, "第二部分 · 全剧本综合评估报告", "六、编剧修改方案", f'修改定性：{esc(v["revision_mode"])}', p09_body, 9, total_inner, logo_color_uri),
        render_folder_page(2, "第二部分 · 全剧本综合评估报告", "七、下一步推进清单", "", p10_body, 10, total_inner, logo_color_uri),
        make_appendix(11, "附表一（1/4）：IP 及题材附加值评估表", "ip", "第 1–7 项", compact=False),
        make_appendix(12, "附表一（2/4）：故事与产品特征评估表", "story", "第 8–18 项", compact=True),
        make_appendix(13, "附表一（3/4）：人物体系及其价值分析表", "char", "第 19–25 项", compact=False),
        make_appendix(14, "附表一（4/4）：剧情结构评估表", "struct", "第 26–33 项", compact=False),
    ])

    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; img-src data:; font-src file:">
<title>{esc(m["title"])} · 电视剧项目评估报告</title>
<style>
@font-face {{ font-family: 'BodyReg'; src: url('{font_reg}') format('truetype'); font-weight: 400; }}
@font-face {{ font-family: 'BodyBold'; src: url('{font_bold}') format('truetype'); font-weight: 700; }}
@font-face {{ font-family: 'DisplayFont'; src: url('{font_disp}') format('truetype'); font-weight: 700; }}
@page {{ size: A4 portrait; margin: 0; }}
* {{ box-sizing: border-box; margin: 0; padding: 0; -webkit-print-color-adjust: exact !important; print-color-adjust: exact !important; }}
body {{
  background: #E8EFFC; color: #363D52;
  font-family: 'BodyReg', 'Microsoft YaHei', sans-serif;
  font-size: 10px; line-height: 1.56;
}}
b, strong, h1, h2, h3, .bold {{ font-family: 'BodyBold', 'Microsoft YaHei', sans-serif; font-weight: 700; color: #20263A; }}
.page {{
  width: 210mm; height: 297mm; position: relative; overflow: hidden;
  page-break-after: always;
}}
.page:last-child {{ page-break-after: auto; }}

/* DARK CINEMA COVER */
.cover-page {{ padding: 0; background: #04050C; display: block; }}
.cover-bg-svg {{ position: absolute; inset: 0; width: 100%; height: 100%; z-index: 1; }}
.cover-top-brand {{ position: absolute; top: 15mm; left: 16mm; z-index: 5; display: flex; align-items: center; gap: 12px; }}
.cover-logo {{ height: 26px; width: auto; display: block; filter: drop-shadow(0 2px 10px rgba(0,0,0,0.45)); }}
.cover-brand-sep {{ width: 1px; height: 18px; background: rgba(255,255,255,0.30); }}
.brand-dot {{ width: 8px; height: 8px; border-radius: 50%; background: #FFFFFF; }}
.brand-text {{ font-size: 11px; letter-spacing: 2.6px; color: rgba(255,255,255,0.88); font-family: 'BodyBold', sans-serif; }}
.cover-bottom {{ position: absolute; left: 16mm; right: 16mm; bottom: 18mm; z-index: 5; text-align: center; }}
.cover-kicker {{ font-size: 11px; letter-spacing: 4px; color: rgba(226,232,240,0.78); margin-bottom: 10px; font-family: 'BodyBold', sans-serif; }}
.cover-title {{ font-family: 'DisplayFont', 'BodyBold', sans-serif; font-size: 37px; line-height: 1.2; color: #FFFFFF; letter-spacing: 1.2px; text-shadow: 0 6px 28px rgba(0,0,0,0.65); margin-bottom: 10px; }}
.cover-sub {{ font-size: 15px; color: rgba(235,238,246,0.88); letter-spacing: 0.8px; margin-bottom: 22px; }}
.cover-verdict-row {{ display: inline-flex; align-items: center; gap: 14px; padding: 10px 24px; border-radius: 999px; background: rgba(12, 13, 22, 0.78); border: 1px solid rgba(255,255,255,0.22); margin-bottom: 22px; }}
.cv-grade {{ font-family: 'DisplayFont', 'BodyBold'; font-size: 19px; color: #FFFFFF; }}
.cv-sep {{ width: 1px; height: 16px; background: rgba(255,255,255,0.22); }}
.cv-score {{ font-size: 15px; color: #E2DCFF; font-family: 'BodyBold'; }}
.cv-gate {{ font-size: 12.5px; color: #F3F4F8; font-family: 'BodyBold'; }}
.cover-meta-line {{ font-size: 9.8px; color: rgba(203,213,225,0.72); letter-spacing: 0.4px; }}

/* LIGHT FOLDER-TAB SHELL (Inspired by reference Monthly Report UI) */
.light-page {{
  background: linear-gradient(135deg, #D8E4FF 0%, #B8CCFF 48%, #CBEFFF 100%);
  padding: 8.5mm 9.5mm 9.5mm 9.5mm;
  display: flex;
}}
.folder-shell {{
  flex: 1;
  display: flex;
  flex-direction: column;
  height: 100%;
}}
.folder-tabs {{
  display: flex;
  align-items: flex-end;
  padding-left: 14px;
  gap: 4px;
  position: relative;
  z-index: 3;
}}
.ftab {{
  font-size: 9.2px;
  font-family: 'BodyBold';
  padding: 5.5px 15px 5px 15px;
  border-radius: 10px 10px 0 0;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  letter-spacing: 0.4px;
}}
.ftab.active {{
  background: #FFFFFF;
  color: #2B3B6B;
  padding-bottom: 7px;
  margin-bottom: -2px;
  box-shadow: 0 -2px 10px rgba(74, 102, 184, 0.10);
}}
.ftab-dot {{ width: 6px; height: 6px; border-radius: 50%; background: #6B86F2; }}
.ftab.aqua {{ background: #65C8E4; color: #FFFFFF; opacity: 0.92; }}
.ftab.blue {{ background: #7D95F2; color: #FFFFFF; opacity: 0.88; }}

.sheet {{
  flex: 1;
  background: #FFFFFF;
  border-radius: 15px;
  box-shadow: 0 8px 28px rgba(68, 96, 178, 0.14);
  padding: 15px 18px 12px 18px;
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  position: relative;
  z-index: 2;
}}

/* OPTIONAL LIGHT COVER SHEET */
.cover-light-sheet {{ padding: 26px 30px; }}
.lc-logo {{ height: 18px; width: auto; display: block; }}
.lc-top-pill {{ align-self: flex-end; background: #EDF6FC; color: #3D7CA3; padding: 6px 16px; border-radius: 999px; font-size: 11px; font-family: 'BodyBold'; }}
.lc-mid {{ margin: auto 0; }}
.lc-kicker {{ font-size: 12px; letter-spacing: 3px; color: #6B86F2; font-family: 'BodyBold'; margin-bottom: 12px; }}
.lc-title {{ font-family: 'DisplayFont', 'BodyBold'; font-size: 42px; line-height: 1.22; color: #212638; margin-bottom: 12px; }}
.lc-sub {{ font-size: 16px; color: #687390; margin-bottom: 34px; }}
.lc-verdict-box {{ display: flex; align-items: center; gap: 22px; background: #F2F6FF; border: 1px solid #DCE5FB; border-radius: 14px; padding: 18px 24px; }}
.lcv-k {{ font-size: 10px; color: #6F7B99; font-family: 'BodyBold'; margin-bottom: 4px; }}
.lcv-v {{ font-family: 'DisplayFont', 'BodyBold'; font-size: 28px; color: #212638; }}
.lcv-v.blue {{ color: #5470E6; }}
.lcv-v.sm {{ font-family: 'BodyBold'; font-size: 14px; color: #22283A; }}
.lcv-sep {{ width: 1px; height: 38px; background: #D4DFF9; }}
.lc-foot {{ font-size: 10px; color: #7B85A1; border-top: 1px solid #EAEEF8; padding-top: 12px; }}

/* INNER HEADER */
.pg-head {{
  display: flex; justify-content: space-between; align-items: baseline;
  padding-bottom: 8px; margin-bottom: 10px;
  border-bottom: 1.5px solid #EDF1FC;
}}
.pg-title {{ font-family: 'DisplayFont', 'BodyBold'; font-size: 20.5px; color: #22273A; letter-spacing: 0.3px; white-space: nowrap; }}
.pg-meta {{ font-size: 9.6px; color: #5E6B8B; background: #F1F5FF; padding: 3px 10px; border-radius: 999px; white-space: nowrap; }}

/* CONTENT BOXES (Pure White + Ice-Periwinkle + Mist-Aqua) */
.content {{ flex: 1; display: flex; flex-direction: column; gap: 9px; }}
.box-white {{ background: #FFFFFF; border: 1px solid #E3EAF9; border-radius: 11px; padding: 11px 13px; }}
.box-ice {{ background: #F2F6FF; border: 1px solid #DEE7FC; border-radius: 11px; padding: 11px 13px; }}
.box-aqua {{ background: #EEF8FC; border: 1px solid #D5EEF7; border-radius: 11px; padding: 11px 13px; }}

.sec-label {{ font-size: 9.4px; color: #5B6C94; font-family: 'BodyBold'; letter-spacing: 0.4px; margin-bottom: 6px; display: flex; justify-content: space-between; align-items: center; }}
.sec-title {{ font-size: 12.5px; color: #1F2538; font-family: 'BodyBold'; margin-bottom: 5px; }}
.muted {{ color: #7C85A0; }}

.pill-blue {{ background: #6D87F0; color: #FFFFFF; font-size: 8.8px; padding: 1.5px 8px; border-radius: 999px; font-family: 'BodyBold'; white-space: nowrap; }}
.pill-aqua {{ background: #56BFE0; color: #FFFFFF; font-size: 8.8px; padding: 1.5px 8px; border-radius: 999px; font-family: 'BodyBold'; white-space: nowrap; }}

.big-score {{ font-family: 'DisplayFont', 'BodyBold'; font-size: 46px; line-height: 1; color: #4E6BE3; }}

.g2 {{ display: grid; grid-template-columns: 1fr 1fr; gap: 9px; }}
.g3 {{ display: grid; grid-template-columns: 1fr 1fr 1fr; gap: 8px; }}

/* PROGRESS BARS */
.bar-row {{ margin-bottom: 7.5px; }}
.bar-row:last-child {{ margin-bottom: 0; }}
.bar-meta {{ display: flex; justify-content: space-between; font-size: 9.8px; margin-bottom: 3.5px; color: #363F56; }}
.bar-val {{ color: #4763DB; }}
.bar-track {{ height: 6px; border-radius: 999px; background: #DCE5FA; overflow: hidden; }}
.bar-fill {{ height: 100%; border-radius: 999px; background: linear-gradient(90deg, #6B86F2 0%, #5EC6E3 100%); }}

/* LISTS & PROSE */
.blist {{ list-style: none; }}
.blist li {{ position: relative; padding-left: 11px; margin-bottom: 5px; color: #3B4359; font-size: 9.7px; line-height: 1.52; }}
.blist li:last-child {{ margin-bottom: 0; }}
.blist li::before {{ content: ""; position: absolute; left: 0; top: 6.5px; width: 4.5px; height: 4.5px; border-radius: 50%; background: #6D87F0; }}
.blist.aqua li::before {{ background: #52BDD9; }}
.prose {{ font-size: 9.9px; color: #3B4359; line-height: 1.62; margin-bottom: 6px; }}
.prose:last-child {{ margin-bottom: 0; }}

/* TABLES (Matches reference Periwinkle Solid Header + Clean Alternating Rows) */
table.ltable {{ width: 100%; border-collapse: collapse; font-size: 9.4px; border-radius: 8px; overflow: hidden; }}
table.ltable th {{
  text-align: left; padding: 6.5px 8.5px;
  color: #FFFFFF; font-family: 'BodyBold';
  background: linear-gradient(90deg, #6B86F2 0%, #7F98F5 100%);
}}
table.ltable td {{
  padding: 6.5px 8.5px;
  border-bottom: 1px solid #EAEEF9;
  color: #384056; vertical-align: top; line-height: 1.48;
}}
table.ltable tbody tr:nth-child(even) td {{ background: #F9FBFF; }}
table.ltable tr:last-child td {{ border-bottom: none; }}
table.ltable.plain tbody tr:nth-child(even) td {{ background: transparent; }}
table.ltable.plain td {{ border-bottom: 1px solid #DCE5FA; }}
table.ltable.compact td {{ padding: 5px 7.5px; font-size: 8.9px; line-height: 1.43; }}
table.ltable.compact th {{ padding: 5.5px 7.5px; font-size: 8.9px; }}
.grp-td {{ background: #F2F6FF !important; color: #344787 !important; border-right: 1px solid #E2EAFA; }}

.grade-high {{ color: #3B57D4; font-family: 'BodyBold'; }}
.grade-mid {{ color: #3D4A6B; font-family: 'BodyBold'; }}
.grade-low {{ color: #2D8CA8; font-family: 'BodyBold'; }}

/* DIFF REWRITE BOX */
.diff-row {{ display: grid; grid-template-columns: 1fr 18px 1.18fr; gap: 6px; align-items: stretch; margin-top: 4px; }}
.diff-old {{ background: #F7F8FC; border: 1px solid #E2E6F2; border-radius: 8px; padding: 6.5px 9px; font-size: 9.1px; color: #67708A; line-height: 1.46; }}
.diff-new {{ background: #EFF5FF; border: 1px solid #C8D7FA; border-radius: 8px; padding: 6.5px 9px; font-size: 9.1px; color: #232B42; line-height: 1.46; }}
.diff-arr {{ display: flex; align-items: center; justify-content: center; color: #6D87F0; font-size: 12px; font-family: 'BodyBold'; }}

.b3-cell {{ background: #FFFFFF; border: 1px solid #D5EEF7; border-radius: 8px; padding: 8px 9px; font-size: 9.1px; color: #3D485E; line-height: 1.48; }}

/* CHECKLIST */
.chk-row {{ display: flex; gap: 9px; align-items: flex-start; padding: 7.5px 9.5px; background: #F5F8FF; border: 1px solid #E2EAFA; border-radius: 8px; margin-bottom: 6.5px; }}
.chk-row.aqua {{ background: #F1FAFD; border-color: #D7EFF7; }}
.chk-row:last-child {{ margin-bottom: 0; }}
.chk-num {{ width: 18px; height: 18px; min-width: 18px; border-radius: 5px; background: #6D87F0; color: #FFFFFF; font-size: 9.2px; font-family: 'BodyBold'; display: flex; align-items: center; justify-content: center; margin-top: 1px; }}
.chk-num.aqua {{ background: #52BDD9; }}

/* FOOTER WITH COLOR YINGPU LOGO */
.pg-foot {{ margin-top: 8px; padding-top: 7px; border-top: 1px solid #EAEEF8; display: flex; justify-content: space-between; align-items: center; font-size: 9px; color: #7C85A0; }}
.foot-left {{ display: flex; align-items: center; gap: 8px; color: #5C6785; }}
.foot-logo {{ height: 13px; width: auto; display: block; }}
.foot-sep {{ width: 1px; height: 10px; background: #D3DCF2; }}
.foot-right {{ font-family: 'BodyBold'; letter-spacing: 0.8px; color: #5A71D6; }}
</style>
</head>
<body>
{pages_html}
</body>
</html>
"""
