# 全书拆解

读取框架解析后的正文或原始 TXT。默认按章节切成约 3 万字；网页端建档时明确记录 `execution_profile: "web"`，使用 `--profile web`，单块硬上限 25,000 字符。无需再解析 Word、安装依赖或建立自己的任务队列。

```bash
python3 /skills/小说改编开发助手/scripts/split_novel.py /workspace/原文.txt /workspace/novel-adaptation/chunks
# 仅网页端使用：
python3 /skills/小说改编开发助手/scripts/split_novel.py /workspace/原文.txt /workspace/novel-adaptation/web-chunks --profile web
```

脚本兼容 UTF-8-BOM / GB18030，生成 `chunk_NNN.txt` 和带哈希、字符范围、原始章节标题的 `split_manifest.json`。输入变化时使用新的空目录。同一本书续做时复用已核验文件。

按框架机制阅读每一块；使用子任务时明确提供原文路径和[提取卡](chunk_extract_card.md)，提取结果保存到框架分配的任务目录。网页端单次子任务只授权一个原文块，较小恢复段也逐段读取。主 Agent 维护“分块名 → 结果绝对路径”的 `extractions.json`，例如：

```json
{"chunk_001.txt": "/workspace/subtasks/task-a/extraction.json"}
```

每块只交付一份纯 JSON：

```json
{
  "points": [{"chapter": "序章", "text": "林舟发现父亲留下的账册，决定赶在拆迁前查明仓库失火的原因。"}],
  "scenes": [{
    "name": "雨夜归还账册", "chapter": "第八章 雨夜",
    "dimension": "戏剧张力", "emotion_type": "震撼/反转",
    "quote": "这是你父亲让我交给你的。",
    "description": "一直阻挠调查的人主动归还账册，林舟第一次意识到他在保护证人。",
    "why_classic": "对手转为保护者，观众需要重新理解此前的阻挠。"
  }]
}
```

- 一个情节点对应一次有因果的状态变化，写清“谁做了什么，造成什么变化”，按原文顺序提取，避免把多个转折压成剧情标签。重复日常、纯氛围描写通常不单列；没有独立事件时允许空数组，不为凑数量编造。
- 名场面按戏剧张力、情感冲击或视觉辨识度选择。`dimension` 为 `戏剧张力` / `情感冲击力` / `视觉表现力`；`emotion_type` 为 `甜蜜/高糖` / `虐心/催泪` / `燃/热血` / `爽/解气` / `震撼/反转`。普通 `quote` 逐字摘录，网页端风控省略引文按[提取卡第 3 节](chunk_extract_card.md#3-网页端单块限流与上游风控降级)处理；`description` 还原事件，`why_classic` 解释记忆点；无符合条件场面时 `scenes: []`。
- `chapter` 保留真实标题（包括序章、番外、英文标题）；没有标题时用可定位的“正文字符 x–y”描述，不能编造章号。跨块事件先按各块可见事实提取，主 Agent 再核对联系。

收齐后运行：

```bash
python3 /skills/小说改编开发助手/scripts/validate_chunks.py /workspace/novel-adaptation/chunks /workspace/novel-adaptation/extractions.json
python3 /skills/小说改编开发助手/scripts/merge_chunks.py /workspace/novel-adaptation/chunks /workspace/novel-adaptation/extractions.json --output /workspace/novel-adaptation
```

网页端将命令中的 `chunks` 替换为实际的 `web-chunks`。校验入口与合并入口共用规则，只核对情节点和名场面，不要求行动线。核对全部分块及输入指纹、逐块字段、非空引文是否出自对应原文后，合并输出 `情节点_raw.json` 和 `名场面_raw.json`，每条增加稳定 `source_id`。仅重做报错或缺失的单元。

后处理时将全部情节点按原顺序分入自然叙事段落（目标改变、处境不可逆变化或核心事件切换），补充段名、概述、保留/压缩/改写/删除评级及理由。名场面保留全部摘录，再补充拍摄建议和 `must_keep` 精选标记。最终 JSON 保留 `source_id` 和原提取字段，最终校验会核对完整性；不要用短版 PDF 的精选数量裁剪底料。
