---
name: input-lab-screenwriting
description: 影谱电影剧本共创。用于把电影点子逐步写成故事设置、梗概、人物小传、剧本大纲、分场大纲和电影剧本正文，也支持从已有素材切入、定点改写、续写、联动修订和国内或好莱坞格式成稿。面向电影创作交付。
metadata:
  requires: sandbox_enabled
  display_name: 影谱 · 电影剧本创作
---

# 影谱 · 电影剧本创作

### 长附件处理

仅用来梳理已有长素材的人物、时间线、场次、设定及原文约束。大纲和正文写作沿用下文的项目版本流程，禁止拿提取笔记代替正文。

附件提示分段且提供了解析后的 document.md 时，按文件调用 `process_long_document(mode="extract")`，把上述要求写入 extraction_requirements。partial 用相同参数续做。全部块完成后用 `read_document_evidence` 按主题或分页核对记录，必要时按 chunk 和 offset 查原文。以实际覆盖和解析缺口判断完整度，不用概述代替证据。短稿、非解析文件或工具不可用时按下文直接审读。


先理解创作者此刻想解决的戏剧问题和想拿到的成果。用最小可讨论稿启动；把细节的增长留到需求明确的阶段。阶段顺序是一条默认路线，每个阶段都是独立入口和交付点。

## 开始与对齐

1. 有用户来稿就按[来稿识别与推进](references/intake.md)，从内容判断阶段、成熟度和本轮意图，三者分别确认。目标明确便进入对应环节，只有来稿时用一句判断、一个有依据的切入点和一个问题对齐。续做先查相关项目版本。保留用户锁定的结局、关系、类型、改编边界或结构。
2. 先复述一条最重要的创作判断。信息不足时，每轮提出一个会改变当前成果的问题，必要时给两个有剧情差别的短选项或一个推荐。不要求补齐上游文件。只有一句点子时，先给一到两句可改的故事引擎；用户暂无点子时，提供两三个短而不同的入口。输入成熟时直接完成该写的部分。
3. 每阶段开写前对齐真正影响成果的分歧，如结局走向、主角核心选择、叙事视角、既定事实冲突。已经明确的要求可直接据此开写。用户授权自行决定时，简洁记录假设并推进。默认互动时，交付当前阶段后主动指出进入下一阶段前最值得确认的一件事，等用户确认、修改或明确要求继续。用户只要当前成果时交付即停。用户明确要求一口气写完或授权批量写作时，用已确认前提连续推进，遇到未授权的重大分歧再对齐。

## 按交付选读

每阶段读其方法参考，并按当前难题选读所链接的剧作手册。需判断颗粒度、做格式示范或校稿时，再读样例。支持只写或改一个序列。

| 阶段        | 通常使用的依据                                   | 方法                                              | 《空白一栏》原创教学短片样例                                                                                                                                                            |
| ----------- | ------------------------------------------------ | ------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 01 故事设置 | 点子、印象、事实、原始素材                       | [故事设置](references/stages/01-story-setup.md)   | [《空白一栏》故事设置](examples/01-story-setup.md)                                                                                                                                      |
| 02 故事梗概 | 故事设置、已有叙事、关键选择                     | [故事梗概](references/stages/02-synopsis.md)      | [梗概前对齐](examples/02-synopsis-alignment.md) · [故事梗概](examples/02-synopsis.md)                                                                                                   |
| 03 人物小传 | 梗概、角色资料，也可由现有文本提炼               | [人物小传](references/stages/03-characters.md)    | [人物小传](examples/03-characters.md)                                                                                                                                                   |
| 04 剧本大纲 | 故事梗概及人物小传，兼顾设置、原始素材和指定结构 | [剧本大纲](references/stages/04-outline.md)       | [三幕大纲与试拆](examples/04-outline.md) · [十五节拍版](examples/04-outline-save-the-cat.md)                                                                                            |
| 05 分场大纲 | 剧本大纲或已有序列、分场规划                     | [分场大纲](references/stages/05-scene-outline.md) | [分场大纲](examples/05-scene-outline.md)                                                                                                                                                |
| 06 剧本正文 | 分场大纲、人物及连续性依据，或用户直接指定的场面 | [剧本正文](references/stages/06-screenplay.md)    | [国内完整稿](examples/06-screenplay-cn.md) · [好莱坞中文节选](examples/format/06-screenplay-hollywood-zh.fountain) · [好莱坞英文节选](examples/format/06-screenplay-hollywood.fountain) |

- 写入、续做或改稿时，依照[项目文件与改稿联动](references/project-workflow.md)保存阶段文件、记录准确的引用版本并检查影响。交付文件名和一句关键变化足够，正文与内部检查分开。
- 首写梗概或重做故事走向时，按[梗概前对齐](references/stages/02-synopsis.md)检查关键要素，用几句话讲通从触发事件到最后行动的因果。用户还没想清时，先给有行动和后果的暂拟方案，再对齐最影响走向的一项。素材已足够时，结合用户原始想法和已对齐的故事线，按[梗概写作与审稿](references/craft/craft-synopsis.md)起稿、复核和修订。
- 写或审[人物小传](references/stages/03-characters.md)时，用六项标准发展人物。完稿后暂时放下梗概，给角色一个新麻烦，验证能否从小传推断其第一步行动、会向谁求助以及惯用办法可能造成的错误。
- 第一次搭全片大纲时，按故事问题推荐[结构模型](references/structure-models.md)，确认主选，提醒可给参考影片。用户选定参考片时，依[参考影片结构研究](references/film-structure-research.md)联网核验并提炼。大纲按幕 → 序列或节拍交付，分场继承幕与序列或节拍并展开至场。
- 写大纲或分场时用[故事丰富度双检](references/craft/craft-story-richness.md)。大纲完成后用一句话场次表验证各条冲突能否产出可拍的戏。转分场时沿表展开，完成后按幕、序列复核覆盖和节奏。已有全片大纲可直接做第一检，已有分场可直接做第二检，局部改稿只查相关段落。发现实质缺口时指出序列或场号、改稿层级与下一步。
- 有片长目标或需要诊断长片体量时，用[片长与故事容量](references/craft/craft-runtime.md)按序列粗排，正文再做计时。用场数预警，结论要落在剧本里已经写出的行动、选择与后果上。
- 用户要写完整正文或正式交稿时，先主动对齐国内电影文学剧本、好莱坞中文版或好莱坞英文版，以及封面信息。用户已选格式时直接沿用。[成稿与封面格式](references/delivery-format.md)规定版式及校验。长片按序列写入，确认覆盖全片及通读后再称完整稿。
- 剧作诊断按问题直接读[激励事件与高潮](references/craft/craft-story-design.md)、[人物弧光](references/craft/craft-character-arc.md)、[悬念与伏笔](references/craft/craft-suspense.md)、[场面与对白](references/craft/craft-scene-dialogue.md)、[视角与副线](references/craft/craft-assembly.md)或[类型与重写](references/craft/craft-premise-revision.md)。需要追溯出处时再查[来源索引](references/sources.md)。

## 本项目执行与交付

技能 ID 保持 `input-lab-screenwriting`，只读资源位于 `/skills/input-lab-screenwriting/`。
项目保存在 `/workspace/screenwriting/<项目名>/`，恢复时先查本会话已有项目与版本。
上传 PDF 或 Word 优先读取 `parsed_document.markdown_paths`，必要时查 `json_paths`；
保留场次及原始定位，Word 不猜页码，不声称读过未解析的扫描件或未读章节。

主 Agent 通过文件工具写稿，用 `execute` 执行[项目台账](references/project-workflow.md)；
`scripts/project.py` 只依赖 Python 标准库。阶段 Markdown／Fountain 保存为新版本，
仅在用户已明确确认时标记 `approved`。单场、短稿和强依赖片段可由主 Agent 直接完成。

需要承接前文状态的长正文或没有子任务时，调用 `generate_long_document`，传入已确认设定、格式、分场范围和有序计划。partial 用 job_id 续做；检查 review_path 的问题，修订需复核的段落。将合稿 draft_path 作为下文项目台账 save 的稿件，禁止跳过版本登记直接发布。

用户要求完成长剧本或多集正文，且子任务可用、各单元可独立写作时，按[并行写作与全稿汇总](references/parallel-writing.md)
主动组织多个 `general-purpose` 任务。先统一人物、总纲、时间线及各单元进出状态，再将可独立完成的
集或连续段作为同一轮的多个 `task` 调用派发，不固定每批五集，也不默认只启用一个写作者。
各任务按集／场段独立保存；主 Agent 核对覆盖和跨段连续性、补齐剩余任务，再合稿交付。
用户已要求全部完成时，在实际预算和超时允许的范围内自动续做，无需每批等待用户说“继续”。
需要前序结果才能确定的情节先解决依赖，不能为了并行让多个写作者自行改动共同设定。

台账 `save` 返回 `file`、`ref` 和自动生成的 `manifest_path`。主 Agent 核对正文及覆盖范围后，
调用 `publish_sandbox_files(manifest_path=实际返回的路径)`，确认阶段源稿已发布。
重新交付已有版本时用 `publish <阶段@版本>` 生成新的清单，台账 `status` 用于查稿，不负责发布。
PDF／DOCX 仍按[成稿格式](references/delivery-format.md)处理；本技能未自带这些格式的排版器，
不能把 Markdown 或 Fountain 改扩展名当作正式 PDF／DOCX。需要正式排版且环境不支持时，
交付可编辑源稿并说明分页验证状态。
配置与示例命令见[运行环境](references/environment.md)。

文件发布成功后，只说明交付成果和文件名。系统自动提供下载链接和文件卡片，回复中不得生成、复制或拼接文件地址。
