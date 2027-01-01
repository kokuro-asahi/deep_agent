# 报告数据契约

以下是最终六份 UTF-8 JSON 的字段约定。字段名与渲染、导出脚本一致。下面是字段示例，实际数组按全书内容填写。每章的 `section_takeaway` 用 60–110 字说明该章对开发决策的意义；所有主要字段均应有实际内容。

## user_intent.json

```json
{
  "novel_file": "/workspace/原文或框架解析后的正文.md",
  "book_title": "书名", "author": null,
  "target_format": "series", "volume_plan": null,
  "manual_reviews_file": null, "manual_reviews_text": null
}
```

`target_format` 只取 `movie` / `series` / `short_drama`；其他非必需信息未知填 `null`，不默认改编形态。
仅网页端另写 `"execution_profile": "web"`，启用[提取卡第 3 节](chunk_extract_card.md#3-网页端单块限流与上游风控降级)；其他入口不增加此标记。

## overview.json

```json
{
  "basic_info": {
    "title": "书名", "author": null, "word_count": "约23万字", "chapter_count": 46,
    "genre_tags": "悬疑 · 家庭", "synopsis": "建议250–300字（允许160–420字，范围内无需返工）的连贯概述，写清处境、冲突、转折与结局"
  },
  "story_arcs": [{"stage": "开端", "title": "重返故乡", "summary": "25–45字说明本阶段目标和处境变化"}],
  "full_synopsis": "约1500字完整主线梗概，包含关键因果和结局，仅供内部分析",
  "characters": [{"name": "林舟", "role": "调查者", "faction": "调查方", "bio": "60–110字：出身处境、关键选择、结局"}],
  "relations": [{"from": "林舟", "to": "陈川", "pair": "林舟 — 陈川", "short_label": "阻挠调查→共同追查", "relation_type": "ally", "trajectory": "50–90字说明关系起点、事件转折与终点"}],
  "section_takeaway": "故事资产与人物底色"
}
```

主线阶段和主要人物按剧情需要选取，不硬凑数量。第一主角排在 `characters` 首位，`faction` 用少量清楚的阵营归类；关系端点必须在人物表中，`relation_type` 为 `ally` 或 `conflict`。无核心关系时允许空数组。

## adaptation.json

```json
{
  "genre_tags": "悬疑 · 家庭", "recommended_volume": "12集，每集45分钟",
  "cover_positioning": "80–120字面向制片人的定位、核心卖点和差异",
  "executive_verdict": {
    "level": "conditional", "badge": "有条件推荐开发", "sub_tag": "需先验证关键改编前提",
    "one_liner": "80–130字开发建议、理由与适用条件",
    "scorecard": [
      {"dim": "故事与结构", "status": "主线成立", "light": "green", "desc": "25–35字原著依据"},
      {"dim": "形态适配度", "status": "需做压缩", "light": "amber", "desc": "25–35字体量与结构依据"},
      {"dim": "市场与过审", "status": "仍待核实", "light": "amber", "desc": "25–35字已知风险和未知条件"},
      {"dim": "投入产出比", "status": "待估预算", "light": "amber", "desc": "25–35字制作难点与评估限制"}
    ],
    "left_title": "主要开发价值", "left_items": [{"head": "可保留的核心", "detail": "具体依据"}],
    "right_title": "风险与开发前提", "right_items": [{"head": "关键风险", "detail": "具体依据及解决条件"}],
    "actions_title": "下一步动作", "actions": [{"tag": "试写验证", "detail": "具体动作和验收目标"}]
  },
  "diagnostics": [{"dimension": "类型与卖点", "content": "结合原著事件给出诊断"}],
  "comparables": [{"title": "已核实作品", "spec": "国别、年份、集数或时长", "dimension": "可比较的具体维度", "similarity": "具体相似点与差异", "takeaway": "可采用的做法及限制", "source": "来源URL"}],
  "adaptation_cuts": [{"action": "必须保住", "detail": "原著事件、人物或章节", "reason": "保留或改动的依据及代价"}],
  "structure": {
    "name": "适合当前故事的结构", "reason": "结构与人物目标、冲突及结局如何对应",
    "stages": [{"stage_label": "阶段一", "range": "EP01–03", "title": "重返故乡", "summary": "本阶段目标、主要冲突、转折"}],
    "rhythm_table": [{"range": "EP01–03", "unit_title": "调查启动", "summary": "推进事件与阶段悬念"}],
    "full_episode_outline": [{"ep": "EP01", "title": "归乡", "summary": "具体剧情、人物选择和结果；新增内容明确写为改编设计", "hook": "下一单元的追看问题"}]
  },
  "section_takeaway": "核心取舍与开发条件"
}
```

- 保留四维总评和四档建议，`light` 为 `green` / `amber` / `red`。左右面板各 2–3 条，下一步动作 3 条。严重问题先指出证据与改造成本；形态不合适时说明当前形态如何重构及可选的其他方向。
- `diagnostics` 写满六个维度：类型与卖点、受众与破圈、核心矛盾、人物驱动力、必须守住的底线、制作与尺度难点。主角主动性、情感进展或群像配比应服务具体故事，不机械套同一标准。
- `comparables` 通常 3–5 部已播作品，逐部联网核实来源；不足时按可核实数量列出，并在本章结论说明限制。未核实的作品不要填充表格。
- `adaptation_cuts` 四类为 `必须保住` / `适度调整` / `大刀删减` / `原创补齐`，各说明具体对象和原因；无须调整的项目如实说明。原著事实与设计分开。
- PDF 的 `stages` 保留 3–5 张阶段卡，`rhythm_table` 概括为 4–6 个单元；这是展示层，完整大纲不受行数限制。电影写分钟范围与完整分序列，剧集写覆盖全部集数的逐集大纲，微短剧区分横竖屏、单集时长、反转与付费节奏；按用户体量规划，不默认套三幕。

## public_opinion.json

```json
{
  "has_public_feedback": true,
  "summary_line": "说明来源范围、样本规模与偏差，避免将检索样本称为全部读者",
  "source_overview": [{"platform": "用户导入书评", "sample": "有效样本及获取方式", "note": "采样限制", "source": "/workspace/书评.md"}],
  "sentiment_ratio": null,
  "tags": [{"label": "亲情线动人", "sentiment": "positive", "tier": 1}],
  "topics": [{"focus": "主要讨论点", "summary": "读者观点归纳", "quote": "可核对的真实原话", "source": "来源URL或用户材料路径"}],
  "adaptation_actions": [{"action": "必须保住", "feedback": "对应读者意见", "plan": "具体改编措施"}],
  "section_takeaway": "受众判断及其限制"
}
```

`sentiment` 为 `positive` / `neutral` / `negative`，`tier` 为 1–3。只有可计数、去重并明确口径的样本才填写 `sentiment_ratio: {"positive": 40, "neutral": 20, "negative": 40}`，并附 `sample_size` 和 `methodology`；否则保持 `null`，仍可绘制标签墙。比例只代表该样本。

无有效书评时设置 `has_public_feedback: false`，解释未发表、未检索到或渠道不可访问的实际原因，`sentiment_ratio: null`，其余四个数组为空；保留本章说明卡。用户导入书评也可构成有效样本，需说明它不是已验证的公开声量。

## analysis.json（新任务只填这份后两章草稿）

merge 自动创建前三章骨架和 analysis.json，已有草稿不覆盖。按需增删数组行，示例数量不是上限。前三章每章都要填 section_takeaway。无书评时按上方无样本分支填写。

- `plot_takeaway`、`scene_takeaway` 分别是第四、五章结论。
- 按 analysis_digest.md 中的全书情节点序号，按自然段落填写 segments，每段填 name、chapter_range、summary、rating、reason 和 end。end 是该段最后一条情节点在全书中的序号，从 1 开始，严格递增，末段等于总条数。例如共 12 条分两段，end 为 5、12。不要写 points。
- 填写 analysis.json 前先选定全书精选名单，目标 8–12 场，不足按实际数量，合计最多 12 场。保留全部场景和顺序，仅精选项 must_keep 为 true。可单独调用 select_novel_scenes，file_path 指向当前项目的 analysis.json，source_ids 传完整精选名单，未列出项自动设为 false。不要与同文件编辑并发。
- 对照 analysis_digest.md 名场面索引，按需核查名场面_raw.json，保留 scenes 全部 source_id 及顺序，逐条填写 must_keep 布尔值和 shoot_tip。不得统一套用泛化建议。无需复制原文。
- deliver 自动生成以下两个文件，禁止直接编辑。旧项目无 analysis.json 时沿用原五章完整文件。

## plot_points.json

```json
{
  "segments": [{
    "name": "重返故乡", "chapter_range": "序章–第五章", "summary": "25字左右概括事件及处境变化",
    "rating": "保留", "reason": "这一段如何支撑主线，删改会损失什么",
    "points": [{"source_id": "chunk_001:p0001", "chapter": "序章", "text": "保留情节点_raw.json中的原始事件文本"}]
  }],
  "section_takeaway": "节奏、重复区间与改编取舍"
}
```

所有原提取情节点按原顺序、原字段归段，不漏条，不用段落概述替代逐条事件。

## key_scenes.json

```json
{
  "scenes": [{
    "source_id": "chunk_001:s0001", "name": "雨夜归还账册", "chapter": "第八章 雨夜",
    "dimension": "戏剧张力", "emotion_type": "震撼/反转", "quote": "这是你父亲让我交给你的。",
    "description": "保留名场面_raw.json中的场面描述", "why_classic": "保留原记忆点判断",
    "must_keep": true, "shoot_tip": "画面、动作、声音或调度上的具体处理，必要时说明新增设计"
  }],
  "section_takeaway": "最值得保留的场面及影视化难点"
}
```

完整数组按原著顺序保留，允许无名场面；精选通常标记 8–12 场，PDF 最多展示 12 场，其余仍导出全文。情感分类统计和图表直接由渲染器生成，无须生成中间 PNG。

网页端遇到内容检查而省略逐字摘录时，保留场面其他字段，使用 `"quote": ""` 和 `"quote_omitted_reason": "data_inspection_failed"`，`description` 仅记录有依据的中性客观梗概。省略原因从提取结果到终稿不得丢失；Markdown 显示省略说明，报告结论说明受限范围。其他入口仍要求真实非空引文。
