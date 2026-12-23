# 逐块提取卡

每个阅读单元交付一个 UTF-8 纯 JSON：`{"points": [...], "scenes": [...]}`。只校验情节点和名场面两块，无行动线文件要求。具体字段与普通样例见 [extraction.md](extraction.md)。保留真实章节名和原文顺序，结果保存到系统分配的任务目录。

## 1. 情节点

一次有因果的状态变化写成一条：谁在什么处境下做了什么，造成什么变化。字段为 `chapter`、`text`，不能把多个独立转折压成标签；重复日常和纯氛围不为凑数单列。

## 2. 名场面

保留 `name`、`chapter`、`dimension`、`emotion_type`、`quote`、`description`、`why_classic`。维度与情感类型使用样例中的标准枚举；普通引文必须在对应原文中逐字找到。没有名场面时 `scenes: []`，不能编造。

## 3. 网页端单块限流与上游风控降级

仅当本轮确认为网页端、`user_intent.json` 标记 `execution_profile: "web"` 时启用；其他入口维持普通提取和非空引文要求。

1. **单块请求。** 通过 `split_novel.py --profile web` 将原文按约 2–2.5 万字切分，硬上限 25,000 字符。每个子任务仅获得一个 chunk 的原文路径，不附其他大块原文，不重复发送已成功读取的全文。附加说明保持简短。
2. **立即拆小。** 若子任务返回 HTTP 400 且错误码为 `data_inspection_failed`，主 Agent 记录原任务与失败块，不重发同一个完整请求。使用下面的命令递归二分该块，按约 3,000–5,000 字的小段单独读取；边界、短尾段可小于 3,000 字。原文与字符范围保留在新目录，供核对覆盖。

   ```bash
   python3 /skills/小说改编开发助手/scripts/split_novel.py /workspace/novel-adaptation/web-chunks/chunk_001.txt /workspace/novel-adaptation/recovery/chunk_001 --profile web-recovery
   ```

3. **有界降级。** 小段仍被同一内容检查硬拦时，停止发送该段原文，不做无限细分、编码或反复改写来重试。根据已成功读取的上下文或已有可用的中性材料，仅记中性、客观事件梗概；没有依据就记录该范围未读，不猜写具体事件。关联名场面使用 `"quote": ""`、`"quote_omitted_reason": "data_inspection_failed"`，不复述敏感细节、不把概述放进引文字段。普通空引文、缺失或 `null` 引文仍然报错。
4. **合并继续。** 按恢复清单顺序把各小段的 `points`、`scenes` 汇成原 chunk 的一份结果，再回填 `extractions.json` 中该原块的结果路径；不要把子段当作全书新增分块，也不要带入临时子段的 `source_id`。原始全书清单不变，已完成的其他分块直接复用。受限段及对应字符范围记在工作笔记，在报告章节结论说明阅读缺口；省略标记随名场面保留至最终 JSON。
5. **照常校验和交付。** `validate_chunks.py` 与合并入口依据分块清单的网页模式接受有原因的空引文；终稿依据 `user_intent.execution_profile` 使用相同规则。Markdown 摘录明确标注省略原因，PDF 保留原有名场面表和五章版式。个别风控段不阻塞其余阅读、汇总和交付，但不得声称受限范围已经完整核验。
