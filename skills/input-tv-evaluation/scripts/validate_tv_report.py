# -*- coding: utf-8 -*-
"""
影谱电视剧项目评估 · 结构化报告 JSON 质检脚本（V2.0）
检查项：
  1. 完整结构校验：21 项基本信息、33 项四大板块明细表（7+11+7+8）、10 条好剧本标准、配套附卷底稿；
  2. 分数与红线一致性校验：四板块总和与总分一致、分值区间合规、人物/结构 <18 或 <15 封顶红线、政策红黄灯闸门红线；
  3. 文风与卫生红线扫描：零“原书”考纲词、零互联网/AI 黑话、零把审稿要求漏进报告的自我解释词、零无意义英文小标题。
"""
import argparse
import json
import sys
from pathlib import Path

BANNED_BOOK_TERMS = [
    "原书", "书内", "第44页", "第 44 页", "表 5A", "表5A",
]

BANNED_AI_BUZZWORDS = [
    "业务槽位", "压舱石", "情绪抓手", "创新变体锚点", "零和稀泥",
    "工艺体检", "一刀切锚定", "降维打击", "长尾盘", "赋能",
    "拉新承压", "后段续航", "锚定", "Track A", "Track B",
    "附条件推荐推进", "附条件推进", "P0-", "P1-", "P2-",
]

BANNED_META_LEAKS = [
    "不绕弯子", "大白话版", "绝不瞎编", "绝不拿十年前", "不拆死小分",
    "AI 查不到", "AI查不到", "买来干嘛", "老老实实",
]

BANNED_EN_HEADERS = [
    "EXECUTIVE DASHBOARD", "PROJECT PROFILE", "FUNCTION MATRIX",
    "ONE-LINE EXECUTIVE", "FINAL VERDICT", "CRAFT DIAGNOSIS",
    "AUDIENCE PERSPECTIVE", "PLATFORM PERSPECTIVE",
]


def walk_strings(obj, path="$"):
    if isinstance(obj, str):
        yield path, obj
    elif isinstance(obj, dict):
        for k, v in obj.items():
            yield from walk_strings(v, f"{path}.{k}")
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            yield from walk_strings(v, f"{path}[{i}]")


def expected_grade(total: int) -> str:
    if total >= 88:
        return "S"
    if total >= 78:
        return "A"
    if total >= 68:
        return "B"
    if total >= 55:
        return "C"
    return "D"


def grade_rank(g: str) -> int:
    letter = g.strip()[:1].upper()
    return {"S": 5, "A": 4, "B": 3, "C": 2, "D": 1}.get(letter, 0)


def validate(data: dict):
    errors = []
    warnings = []

    # 1. Required top-level keys
    for k in ("meta", "verdict", "basic_info", "character_map", "perspectives", "overview_report", "appendix_tables", "companion_md"):
        if k not in data:
            errors.append(f"缺少顶级字段：{k}")
    if errors:
        return errors, warnings

    # 2. Basic info 21 items
    bi = data["basic_info"]
    if not isinstance(bi, list) or len(bi) != 21:
        errors.append(f"basic_info 必须恰好包含 21 项基本信息，当前为 {len(bi) if isinstance(bi, list) else '非列表'} 项")

    # 3. Appendix tables 33 items (7 + 11 + 7 + 8)
    expected_rows = {"ip": (7, 10), "story": (11, 30), "char": (7, 30), "struct": (8, 30)}
    at = data["appendix_tables"]
    for key, (req_rows, max_s) in expected_rows.items():
        if key not in at:
            errors.append(f"appendix_tables 缺少板块：{key}")
            continue
        rows = at[key].get("rows", [])
        if len(rows) != req_rows:
            errors.append(f"appendix_tables.{key}.rows 应为 {req_rows} 项，当前为 {len(rows)} 项")
        sc = at[key].get("score")
        if not isinstance(sc, (int, float)) or sc < 0 or sc > max_s:
            errors.append(f"appendix_tables.{key}.score={sc} 超出 0..{max_s} 合法区间")

    # 4. Score arithmetic & redlines
    v = data["verdict"]
    scores = v.get("scores", {})
    if set(scores) != set(expected_rows):
        errors.append("scores 须包含 ip/story/char/struct 四项")
    else:
        for key, (_, maximum) in expected_rows.items():
            if scores[key].get("max") != maximum or at.get(key, {}).get("max") != maximum:
                errors.append(f"{key} 满分应为 {maximum}")
            if data["meta"].get("outline_only") and key != "ip" and scores[key]["score"] > 25:
                errors.append(f"纯大纲 {key} 不得超过 25 分")
        s_ip = scores["ip"]["score"]
        s_st = scores["story"]["score"]
        s_ch = scores["char"]["score"]
        s_sr = scores["struct"]["score"]
        calc = s_ip + s_st + s_ch + s_sr
        tot = v.get("total_score")
        if calc != tot:
            errors.append(f"总分核算不一致：四板块之和 {s_ip}+{s_st}+{s_ch}+{s_sr}={calc} != total_score({tot})")
        for k in ("ip", "story", "char", "struct"):
            if k in at and scores[k]["score"] != at[k].get("score"):
                errors.append(f"板块 {k} 在 verdict.scores({scores[k]['score']}) 与 appendix_tables({at[k].get('score')}) 分数不一致")

        g = v.get("grade", "")
        gr = grade_rank(g)
        if gr == 0:
            errors.append(f"无法识别定档 grade='{g}'（应为 S/A/B/C/D 档）")
        else:
            if (s_ch < 15 or s_sr < 15) and gr > grade_rank("C"):
                errors.append(f"触发红线失败：人物({s_ch})或结构({s_sr})<15分，定档不得高于 C 档，当前为 {g}")
            elif (s_ch < 18 or s_sr < 18) and gr > grade_rank("B"):
                errors.append(f"触发红线失败：人物({s_ch})或结构({s_sr})<18分，定档不得高于 B 档，当前为 {g}")
            if isinstance(tot, (int, float)):
                exp_g = expected_grade(tot)
                if gr > grade_rank(exp_g):
                    errors.append(f"定档虚高：总分 {tot} 对应最高 {exp_g} 档，当前标为 {g}")

    gate = v.get("policy_gate", "").lower()
    plabel = v.get("policy_label", "")
    if gate not in ("green", "yellow", "red"):
        errors.append(f"verdict.policy_gate 必须为 green / yellow / red，当前为 '{gate}'")
    elif gate == "red" and ("不建议推进" not in plabel and "否决" not in plabel):
        errors.append(f"政策红灯必须明确标注不建议推进/一票否决，当前为 '{plabel}'")
    elif gate == "yellow" and ("改" not in plabel and "风险" not in plabel):
        errors.append(f"政策黄灯严禁无条件放行，policy_label 须体现先改风险再推进，当前为 '{plabel}'")

    # 5. Good script 10 benchmarks
    b10 = data["overview_report"].get("benchmarks_10", [])
    if len(b10) != 10:
        errors.append(f"overview_report.benchmarks_10 必须为 10 条好剧本标准，当前为 {len(b10)} 条")

    # 6. Character map sanity
    cmap = data["character_map"]
    node_ids = {n["id"] for n in cmap.get("nodes", [])}
    if len(node_ids) != len(cmap.get("nodes", [])):
        errors.append("人物节点 ID 重复")
    for e in cmap.get("edges", []):
        if e["src"] not in node_ids or e["dst"] not in node_ids:
            errors.append(f"character_map 边引用了不存在的节点：{e['src']} -> {e['dst']}")

    # 7. Companion MD non-empty
    cmd = data["companion_md"]
    for ck in ("character_relations_md", "scene_dissection_md", "sources_md"):
        if not cmd.get(ck, "").strip():
            errors.append(f"companion_md.{ck} 为空，请确认是否故意省略")

    # 8. Hygiene & tone blacklist scan (skip companion_md raw archival notes only if needed; check all client-facing PDF fields strictly)
    client_facing = {k: v for k, v in data.items() if k != "companion_md"}
    for jpath, text in walk_strings(client_facing):
        for kw in BANNED_BOOK_TERMS:
            if kw in text:
                errors.append(f"残留考纲词 '{kw}' @ {jpath}")
        for kw in BANNED_AI_BUZZWORDS:
            if kw in text:
                errors.append(f"命中禁用 AI/黑话词 '{kw}' @ {jpath}")
        for kw in BANNED_META_LEAKS:
            if kw in text:
                errors.append(f"命中自我解释/提示词泄露 '{kw}' @ {jpath}")
        for kw in BANNED_EN_HEADERS:
            if kw.lower() in text.lower():
                errors.append(f"命中禁用英文装饰标题 '{kw}' @ {jpath}")

    return errors, warnings


def main():
    parser = argparse.ArgumentParser(description="影谱电视剧评估结构化报告 JSON 质检工具（V2.0）")
    parser.add_argument("json_path", help="待校验的报告数据 JSON 文件路径")
    args = parser.parse_args()

    p = Path(args.json_path)
    if not p.exists():
        print(f"ERROR: 文件不存在 -> {p}", file=sys.stderr)
        sys.exit(1)

    data = json.loads(p.read_text(encoding="utf-8"))
    errors, warnings = validate(data)

    for w in warnings:
        print(f"[WARN]  {w}")
    for e in errors:
        print(f"[ERROR] {e}")

    if errors:
        print(f"\nFAILED: 共发现 {len(errors)} 处错误，{len(warnings)} 处提醒。请修正后再渲染 PDF。")
        sys.exit(1)

    print(f"PASSED: 校验全部通过（21 项档案、33 项明细、红线逻辑及文风黑名单零违例；{len(warnings)} 处提醒）。")


if __name__ == "__main__":
    main()
