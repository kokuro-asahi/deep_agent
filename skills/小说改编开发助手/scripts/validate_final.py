"""Validate report content and full extraction coverage; leave literary judgment to the agent."""

from __future__ import annotations

import argparse
from collections import Counter
import json
import math
from pathlib import Path

FILES = ("user_intent", "overview", "adaptation", "public_opinion", "plot_points", "key_scenes")
DIMENSIONS = {"戏剧张力", "情感冲击力", "视觉表现力"}
EMOTIONS = {"甜蜜/高糖", "虐心/催泪", "燃/热血", "爽/解气", "震撼/反转"}
SCENE_FIELDS = ("name", "chapter", "dimension", "emotion_type", "quote", "description", "why_classic")


def require_text(value, path, errors):
    if not isinstance(value, str) or not value.strip():
        errors.append(f"{path}: 必须是非空文本")


def require_rows(value, fields, path, errors, minimum=1):
    if not isinstance(value, list):
        errors.append(f"{path}: 必须是数组")
        return []
    if len(value) < minimum:
        errors.append(f"{path}: 至少需要 {minimum} 项")
    valid = []
    for index, item in enumerate(value):
        if not isinstance(item, dict):
            errors.append(f"{path}[{index}]: 必须是对象")
            continue
        for field in fields:
            require_text(item.get(field), f"{path}[{index}].{field}", errors)
        valid.append(item)
    return valid


def validate_scenes(value, path, errors, *, web=False):
    scenes = require_rows(value, tuple(field for field in SCENE_FIELDS if field != "quote"), path, errors, minimum=0)
    for index, item in enumerate(value if isinstance(value, list) else []):
        if not isinstance(item, dict):
            continue
        omitted = item.get("quote") == "" and item.get("quote_omitted_reason") == "data_inspection_failed"
        if not (web and omitted):
            require_text(item.get("quote"), f"{path}[{index}].quote", errors)
        if item.get("quote_omitted_reason") is not None and not (web and omitted):
            errors.append(f"{path}[{index}]: 引文省略标记仅适用于网页端风控降级的空 quote")
        if item.get("dimension") not in tuple(DIMENSIONS) or item.get("emotion_type") not in tuple(EMOTIONS):
            errors.append(f"{path}[{index}]: 场面维度或情感类型不在标准枚举中")
    return scenes


def load_object(path):
    value = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"{Path(path).name}: 顶层必须是对象")
    return value


def validate_workspace(work_dir):
    work_dir = Path(work_dir)
    errors, warnings, data = [], [], {}
    for name in FILES:
        try:
            data[name] = load_object(work_dir / f"{name}.json")
        except (OSError, ValueError) as exc:
            errors.append(f"{name}.json: {exc}")
    if errors:
        return errors, warnings

    def text(obj, fields, path):
        for field in fields.split():
            require_text(obj.get(field), f"{path}.{field}", errors)

    def rows(obj, key, fields, path, minimum=1):
        return require_rows(obj.get(key), fields.split(), f"{path}.{key}", errors, minimum)

    def child(obj, key, path):
        value = obj.get(key)
        if not isinstance(value, dict):
            errors.append(f"{path}.{key}: 必须是对象")
            return {}
        return value

    intent, ov, ad, po, pp, ks = (data[name] for name in FILES)
    web = intent.get("execution_profile") == "web"
    text(intent, "novel_file book_title", "user_intent")
    if intent.get("target_format") not in ("movie", "series", "short_drama"):
        errors.append("user_intent.target_format: 必须明确为 movie / series / short_drama")
    for name in FILES[1:]:
        text(data[name], "section_takeaway", name)

    basic = child(ov, "basic_info", "overview")
    text(basic, "title word_count synopsis", "overview.basic_info")
    synopsis = basic.get("synopsis")
    if isinstance(synopsis, str) and synopsis.strip():
        size = len(synopsis.strip())
        if not 160 <= size <= 420:
            errors.append(f"overview.basic_info.synopsis: 当前 {size} 字，允许 160–420 字，建议 250–300 字")
        elif not 250 <= size <= 300:
            warnings.append(f"简介 {size} 字，已在允许范围内，无需改写")
    text(ov, "full_synopsis", "overview")
    rows(ov, "story_arcs", "stage title summary", "overview")
    chars = rows(ov, "characters", "name role faction bio", "overview")
    names = {item.get("name") for item in chars if isinstance(item.get("name"), str)}
    if len(names) != len(chars):
        errors.append("overview.characters: 人物名称必须唯一")
    for rel in rows(ov, "relations", "from to short_label trajectory relation_type", "overview", 0):
        if not all(isinstance(rel.get(key), str) and rel[key] in names for key in ("from", "to")) or rel.get("relation_type") not in ("ally", "conflict"):
            errors.append("overview.relations: 关系端点必须在人物表中，类型为 ally / conflict")

    text(ad, "genre_tags recommended_volume cover_positioning", "adaptation")
    verdict = child(ad, "executive_verdict", "adaptation")
    text(verdict, "badge one_liner left_title right_title actions_title", "adaptation.executive_verdict")
    if verdict.get("level") not in ("strong", "conditional", "caution", "reject"):
        errors.append("adaptation.executive_verdict.level: 非法评级")
    scores = rows(verdict, "scorecard", "dim status light desc", "adaptation.executive_verdict", 4)
    if len(scores) != 4 or {item.get("dim") for item in scores if isinstance(item.get("dim"), str)} != {"故事与结构", "形态适配度", "市场与过审", "投入产出比"}:
        errors.append("adaptation.executive_verdict.scorecard: 必须覆盖四个不同的指定维度")
    if any(item.get("light") not in ("green", "amber", "red") for item in scores):
        errors.append("adaptation.executive_verdict.scorecard: 非法灯色")
    for key in ("left_items", "right_items"):
        panel = rows(verdict, key, "head detail", "adaptation.executive_verdict", 2)
        if len(panel) > 3:
            errors.append(f"adaptation.executive_verdict.{key}: 最多3项，避免单页总评截断")
    if len(rows(verdict, "actions", "tag detail", "adaptation.executive_verdict", 3)) != 3:
        errors.append("adaptation.executive_verdict.actions: 必须为3项")
    rows(ad, "diagnostics", "dimension content", "adaptation", 6)
    rows(ad, "comparables", "title spec dimension similarity takeaway source", "adaptation", 0)
    cuts = rows(ad, "adaptation_cuts", "action detail reason", "adaptation", 4)
    if {item.get("action") for item in cuts if isinstance(item.get("action"), str)} != {"必须保住", "适度调整", "大刀删减", "原创补齐"}:
        errors.append("adaptation.adaptation_cuts: 必须包含保/改/删/补四类")
    structure = child(ad, "structure", "adaptation")
    text(structure, "name reason", "adaptation.structure")
    if not 3 <= len(rows(structure, "stages", "stage_label range title summary", "adaptation.structure", 3)) <= 5:
        errors.append("adaptation.structure.stages: PDF中使用3–5张阶段卡")
    rows(structure, "rhythm_table", "range unit_title summary", "adaptation.structure", 4)
    rows(structure, "full_episode_outline", "ep title summary hook", "adaptation.structure")

    text(po, "summary_line", "public_opinion")
    has_feedback = po.get("has_public_feedback")
    if not isinstance(has_feedback, bool):
        errors.append("public_opinion.has_public_feedback: 必须是布尔值")
    minimum = 1 if has_feedback else 0
    rows(po, "source_overview", "platform sample note source", "public_opinion", minimum)
    rows(po, "tags", "label", "public_opinion", 0)
    tags = po.get("tags")
    invalid = {"sentiment": [], "tier": []}
    for index, tag in enumerate(tags if isinstance(tags, list) else []):
        if not isinstance(tag, dict):
            continue
        if tag.get("sentiment") not in ("positive", "neutral", "negative"):
            invalid["sentiment"].append(index)
        if type(tag.get("tier")) is not int or tag["tier"] not in (1, 2, 3):
            invalid["tier"].append(index)
    for field, rule in (
        ("sentiment", "必须为 positive、neutral 或 negative"),
        ("tier", "必须为整数 1、2 或 3，不能用 weight 代替"),
    ):
        indices = invalid[field]
        if indices:
            positions = ", ".join(map(str, indices[:10])) + ("…" if len(indices) > 10 else "")
            errors.append(f"public_opinion.tags: {len(indices)} 项的 {field} 无效（下标 {positions}）。"
                          f"请修改 public_opinion.json，{field} {rule}")
    rows(po, "topics", "focus summary quote source", "public_opinion", minimum)
    rows(po, "adaptation_actions", "action feedback plan", "public_opinion", minimum)
    ratio = po.get("sentiment_ratio")
    if not has_feedback and (ratio is not None or any(po.get(key) for key in ("source_overview", "tags", "topics", "adaptation_actions"))):
        errors.append("public_opinion: 无样本分支应使用空数组和 null 比例")
    if ratio is not None:
        valid = isinstance(ratio, dict) and set(ratio) == {"positive", "neutral", "negative"}
        valid = valid and all(type(x) in (int, float) and math.isfinite(x) and 0 <= x <= 100 for x in ratio.values())
        if not valid or not math.isclose(sum(ratio.values()), 100, abs_tol=0.2):
            errors.append("public_opinion.sentiment_ratio: 三类有效百分比之和必须为100")
        if type(po.get("sample_size")) is not int or po["sample_size"] <= 0:
            errors.append("public_opinion.sample_size: 比例需要正整数样本量")
        text(po, "methodology", "public_opinion")

    points = []
    for segment in rows(pp, "segments", "name chapter_range summary rating reason", "plot_points"):
        points.extend(rows(segment, "points", "source_id chapter text", "plot_points.segments"))
    scenes = validate_scenes(ks.get("scenes"), "key_scenes.scenes", errors, web=web)
    if any(scene.get("quote_omitted_reason") for scene in scenes):
        warnings.append("部分名场面因上游内容检查省略引文，仅提供中性事件梗概；报告中应注明范围。")
    for scene in scenes:
        text(scene, "source_id shoot_tip", "key_scenes.scenes")
        if type(scene.get("must_keep")) is not bool:
            errors.append("key_scenes.scenes.must_keep: 必须是布尔值")
    if sum(item.get("must_keep") is True for item in scenes) > 12:
        errors.append("key_scenes.scenes: PDF精选最多12场，其余保留在底料")

    # Verify that report condensation did not drop, reorder, or rewrite extracted facts.
    for filename, key, actual, fields in (
        ("情节点_raw.json", "points", points, ("source_id", "chapter", "text")),
        ("名场面_raw.json", "scenes", scenes, ("source_id",) + SCENE_FIELDS),
    ):
        try:
            raw = load_object(work_dir / filename)
            if key == "scenes":
                original = validate_scenes(raw.get(key), filename, errors, web=web)
                for item in original:
                    require_text(item.get("source_id"), filename + ".source_id", errors)
                fields += ("quote_omitted_reason",)
            else:
                original = require_rows(raw.get(key), fields, filename, errors, minimum=0)
            signature = lambda items: [tuple(json.dumps(item.get(field), ensure_ascii=False, sort_keys=True) for field in fields) for item in items]
            if signature(original) != signature(actual):
                errors.append(f"{filename}: 终稿与全量提取不一致（漏条、重复、顺序或原文改变）")
            ids = [item.get("source_id") for item in original if isinstance(item.get("source_id"), str)]
            if any(count > 1 for count in Counter(ids).values()):
                errors.append(f"{filename}: source_id 重复")
        except (OSError, ValueError) as exc:
            errors.append(f"{filename}: {exc}")
    return errors, warnings


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("work_dir", type=Path)
    args = parser.parse_args()
    errors, warnings = validate_workspace(args.work_dir)
    for message in warnings:
        print(f"[WARN] {message}")
    for message in errors:
        print(f"[FAIL] {message}")
    if not errors:
        print("[PASS] 报告字段与全量提取覆盖校验通过；事实和改编判断仍需人工/模型核对。")
    return int(bool(errors))


if __name__ == "__main__":
    raise SystemExit(main())
