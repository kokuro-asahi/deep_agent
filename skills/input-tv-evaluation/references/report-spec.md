# 电视剧项目评估报告

主报告使用 v2.1 原版 HTML、CSS 和 SVG 模板，通过 Chromium 离线打印为 15 页 A4。封面为放映机光束、白色影谱标识、居中片名和磨砂结论栏。蓝白文件夹内页采用三组标签、渐变表头和分组评分表。
人物图可用 legend 说明图例。画布为 720 × 450，默认自动布局。手动排版时为全部节点填写 x、y，连线标签可用 lx、ly 避开人物框，主关系标记 primary。
固定页码如下。遇到溢出时精简对应分段并重新构建，保留关键判断和依据，详证放附卷。字段均用纯文本。
- P01–02 项目档案，P03 核心人物关系图（tier 用 core、main、outer，重点关系最多三条，完整关系写附卷）。
- P04 总评和四项得分条，P05 故事与人物，P06 结构节奏表（最多 12 行，长剧按连续集段归纳全稿），P07 市场与竞品。
- P08 合规，P09 修改方案，P10 推进清单，P11–14 四张评分明细。

1. 项目档案列出 21 项基本信息、实际供稿范围及盲区。关系图使用唯一人物 ID，连线两端必须来自节点表，关系和具体行动分开填写。主图精选核心人物，完整关系表放附卷。
2. 综合评估解释四板块得分、定档、观众与平台视角。故事与人物评语结合 10 条剧作标准，结构分析按实际供稿给出分集事件和节奏。
3. 市场部分列出同类竞品、政策窗口、优势、劣势、机会和威胁。合规部分说明风险位置、严重程度及改法。检索结果与待核实事项分开。
4. 修改方案分第一批必改、第二批重点改、第三批顺手修。第一批提供原稿与改法对照。列出待补材料、线下核实事项及最终建议。
5. 附表按 IP、故事、人物、结构分别列出 7、11、7、8 项。各表得分与总评一致。

Markdown 附卷完整保留人物关系明细、已交范围的逐场剖解或大纲事件表、公开检索信源及日期。无可核实信源时明确说明缺口。

## 提交前核对

scores 和 appendix_tables 使用 ip、story、char、struct 四个键，swot 使用 s、w、o、t。每项判断给出依据，缺失资料写“未提供”。避免内部提示词、英文装饰标题和考纲术语。风险标签与正文建议一致，黄灯必须写明风险处理条件，红灯明确不建议推进。

## 分段清单

按 `build_report.py --schema 分段文件名` 返回的字段定义 将以下 25 个文件直接放在任务目录的 parts 下。JSON 文件只写对应字段的值，不包外层字段名，不加代码围栏。例如 story_review.json 写 `{"headline":"…","paragraphs":["…"]}`，episodes.json 写 Episode 对象数组。

- 采集阶段写 basic_info.json、character_map.json、character_relations.md、scene_dissection.md。
- 评估阶段写 perspectives.json、story_review.json、char_review.json、benchmarks_10.json、struct_pros.json、struct_cons.json、episodes.json、comps.json、market_temp.json、policy_window.json、swot.json、compliance.json、sources.md。market_temp.json 为带双引号的 JSON 字符串。
- 四张评分表分别写 appendix_ip.json、appendix_story.json、appendix_char.json、appendix_struct.json，每份为一个 Appendix 对象。
- 裁决阶段写 revisions.json、next_steps.json、meta.json、verdict.json。meta.title 为纯剧名，meta.outline_only 表示仅有大纲或策划案。
- 三个 .md 文件直接写 Markdown 正文。
