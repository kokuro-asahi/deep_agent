"""Prepare one native task per chunk and keep raw facts out of report edits."""

import json

from validate_final import load_object


def save(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def prepare_tasks(chunks):
    tasks = chunks.parent / "tasks"
    tasks.mkdir(exist_ok=True)
    entries = load_object(chunks / "split_manifest.json")["chunks"]
    for entry in entries:
        source = chunks / entry["file"]
        stem = source.stem
        contract = {
            "version": 1, "delivery": "file",
            "objective": "直接使用消息附带的提取卡和本块全文，仅在某项未附时读取对应文件。按提取卡用简体中文提取全部情节点和名场面，进度也用简体中文。",
            "inputs": [{"path": str(source)},
                       {"path": "/skills/小说改编开发助手/references/chunk_extract_card.md"}],
            "outputs": [{"id": stem, "path": stem + ".json",
                         "acceptance": ["单个 UTF-8 JSON 对象，仅含 points 和 scenes，长引文用 quote_span"]}],
        }
        save(tasks / (stem + ".json"), contract)
    print(f"共 {len(entries)} 个独立任务。使用 batch_task 并行派发本批缺失块，工作目录 {chunks.parent}。")


def rows(fields, count=1):
    return [dict.fromkeys(fields.split(), "") for _ in range(count)]


def prepare_report(root, intent):
    info = dict(title=intent["book_title"], author=intent.get("author"), word_count="",
                chapter_count=None, genre_tags="", synopsis="")
    overview = dict(basic_info=info, story_arcs=rows("stage title summary"), full_synopsis="",
                    characters=rows("name role faction bio"),
                    relations=rows("from to pair short_label relation_type trajectory"))
    verdict = dict(level="", badge="", sub_tag="", one_liner="",
                   scorecard=[dict(dim=d, status="", light="", desc="") for d in
                              ("故事与结构", "形态适配度", "市场与过审", "投入产出比")],
                   left_title="主要开发价值", left_items=rows("head detail", 2),
                   right_title="风险与开发前提", right_items=rows("head detail", 2),
                   actions_title="下一步动作", actions=rows("tag detail", 3))
    adaptation = dict(
        genre_tags="", recommended_volume="", cover_positioning="", executive_verdict=verdict,
        diagnostics=[dict(dimension=d, content="") for d in
                     ("类型与卖点", "受众与破圈", "核心矛盾", "人物驱动力", "必须守住的底线", "制作与尺度难点")],
        comparables=rows("title spec dimension similarity takeaway source"),
        adaptation_cuts=[dict(action=a, detail="", reason="") for a in
                         ("必须保住", "适度调整", "大刀删减", "原创补齐")],
        structure=dict(name="", reason="", stages=rows("stage_label range title summary", 3),
                       rhythm_table=rows("range unit_title summary", 4),
                       full_episode_outline=rows("ep title summary hook")))
    opinion = dict(has_public_feedback=None, summary_line="", source_overview=[], sentiment_ratio=None,
                   tags=[], topics=[], adaptation_actions=[])
    for name, data in (("overview", overview), ("adaptation", adaptation), ("public_opinion", opinion)):
        path = root / (name + ".json")
        if not path.exists():
            save(path, dict(data, section_takeaway=""))

    # Never replace existing drafts or opt legacy full reports into compact editing.
    if any((root / name).exists() for name in ("analysis.json", "plot_points.json", "key_scenes.json")):
        return
    points = load_object(root / "情节点_raw.json")["points"]
    scenes = load_object(root / "名场面_raw.json")["scenes"]
    segment = dict(name="", chapter_range="", summary="", rating="", reason="", end=len(points))
    save(root / "analysis.json", {
        "plot_takeaway": "", "segments": [segment], "scene_takeaway": "",
        "scenes": [{"source_id": s["source_id"], "must_keep": None, "shoot_tip": ""} for s in scenes],
    })


def expand_analysis(root):
    """Reconstruct complete chapters in original order from compact annotations."""
    data = load_object(root / "analysis.json")
    points = load_object(root / "情节点_raw.json")["points"]
    scenes = load_object(root / "名场面_raw.json")["scenes"]
    segments = data.get("segments")
    if not isinstance(segments, list) or not segments:
        raise ValueError("analysis.segments 需要至少一个自然段落")
    start = 0
    for segment in segments:
        end = segment.pop("end", None) if isinstance(segment, dict) else None
        if type(end) is not int or not start < end <= len(points):
            raise ValueError(f"analysis.segments.end 必须递增，当前范围 {start + 1}–{len(points)}")
        segment["points"] = points[start:end]
        start = end
    if start != len(points):
        raise ValueError(f"analysis.segments 最后一个 end 应为 {len(points)}")
    notes = data.get("scenes")
    if not isinstance(notes, list) or len(notes) != len(scenes):
        raise ValueError(f"analysis.scenes 应有 {len(scenes)} 条")
    selected = [note.get("source_id") for note in notes if isinstance(note, dict) and note.get("must_keep") is True]
    if len(selected) > 12:
        raise ValueError(f"analysis.scenes 当前精选 {len(selected)} 场，PDF精选最多12场。"
                         f"请用 select_novel_scenes 提交完整精选名单，当前选中 {selected}")
    for scene, note in zip(scenes, notes):
        if not isinstance(note, dict) or note.get("source_id") != scene["source_id"]:
            raise ValueError(f"analysis.scenes 顺序错误，预期 {scene['source_id']}")
        scene.update(must_keep=note.get("must_keep"), shoot_tip=note.get("shoot_tip"))
    return {"plot_points": dict(section_takeaway=data.get("plot_takeaway"), segments=segments),
            "key_scenes": dict(section_takeaway=data.get("scene_takeaway"), scenes=scenes)}
