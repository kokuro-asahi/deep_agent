# Report Templates & Dual-Track Delivery Spec

Load this reference during **Step 4** of `SKILL.md`. Select **Track A** or **Track B** strictly according to Step 2 triage. Keep the in-chat summary tight and actionable; place full depth into the standalone `.md` and `.pdf` reports (same source content).

## Voice & Register Calibration (Chinese Screenplay Mode)

Write like a seasoned Chinese film script doctor (资深电影文学策划/编剧同行) talking face-to-face with the writer in a story meeting—sharp, direct, and grounded in dramaturgy, never like an academic grader, QA auditor, or translated report.

- **Use natural Chinese screenwriting vocabulary**: Prefer industry terms such as 戏核、立得住/立不住、拧不到一块儿、各自为战、类型漂移/撕裂、泄气、水戏、工具人、降智、吃透、戏眼、留白过头、情绪断档、推着走、传声筒、讲义套壳.
- **Lead with dramatic impact, not bureaucratic labels**: Weave strengths, flaws, and score reasoning into fluid, incisive prose. Avoid stiff exam-grading headers like “有效表现。” or “扣X分。”.
- **Zero system-rule leakage**: Never print an internal audit list (e.g., “六项红牌：1. 通过…”) or cite internal caps, rubric rules, or version tags (e.g., “依 v1.2/v1.3 封顶”“触发讲授红牌上限”“按整数上限扣分”). State every judgment purely in dramaturgical terms.
- **Anchor the register (Tone Calibration)**:
  - _Dry QA tone (avoid)_: “中段两条线的互相牵动偏晚，劫持转折跳得快。”
  - _Script doctor tone (target)_: “前 48 场立住了沉静的作者片质感，但第 49 场突然滑向‘盗猎+绑架记者’的涉案剧套路，A/B 线硬生生扯裂，直接把前两幕攒出来的气韵卸掉了。”
- **Honesty over forced praise**: Never fabricate strengths to fill template slots. If a pillar scores below 50% or the draft is on Track B, state plainly that it fails dramatically instead of hunting for trivial compliments.

---

## Part 1: In-Chat Executive Summary

Output directly in chat before (or alongside) attaching the standalone files:

### Track A (S / A / B / C Tier)

1. **整稿结论与评分**：`总分 XX / 100 ｜ 评级：[S/A/B/C] — [档位定义]` + 2–3 句直指核心的整稿总评（含稿件完整度说明，若为残稿）。
2. **尼科尔五维得分简表**：Markdown 表格列出五大维度、满分、实得与一句话核心判词。
3. **最有效的 3 处写法（保留资产）**：每条附具体场次号/情节/台词依据。
4. **最致命的 3 个阻塞问题**：每条附具体场次号/情节/台词依据及对故事/阅读体验的直接损害。
5. **下一稿 P0 优先修改方向**：列出最先动的 1–3 项根基级修改及“为什么先改这里”。
6. **附件说明与收尾入口**：附上 `.md` 与 `.pdf` 完整报告，并提供 2–3 个轻量级后续入口（如深挖某条 P0 改法、逐场拆解某场关键戏）。

### Track B (Red-Line Circuit-Breaker — D Tier / <50)

1. **整稿定性与评分**：`总分 XX / 100 ｜ 评级：D 档 — 未达电影成稿基准，建议推倒重立戏核` + 2–3 句一针见血的本体判决（直指为什么现稿不是一部成立的电影，严禁客套）。
2. **尼科尔五维得分简表**：Markdown 表格列出五大维度、满分、实得与一句话核心失灵判词。
3. **本体级致命病灶（限 2–3 条）**：只列决定剧本生死的根基性失灵（附典型场次/页码证据），不讨论局部细节。
4. **从零立戏前置门槛（Rebuild Gate）**：明确告知现稿无需做局部场次修补或台词润色，给出动笔重写前必须先用一页纸解决的 3 项核心戏剧前提（如有 1–2 枚可保留的创意种子一并点出）。
5. **附件说明与收尾入口**：附上 `.md` 与 `.pdf` 完整报告，并提供 2 个轻量级重建入口（如“一起用一页纸重立现代主角与核心冲突”、“把现有核心创意种子转译成电影三幕大纲”）。

---

## Part 2 & 3: Standalone Report Structure (`.md` & `.pdf` Same Source)

For the bundled Chinese PDF, use the six numbered Markdown sections and structured fields in [the PDF workflow](pdf-design.md). Write `**重点原句**` around the key judgments, meaningful scene evidence, and specific reasons for the score to make them skimmable in the PDF.

File naming:

- Chinese input: `《<剧名>》_剧本评估报告.md` & `《<剧名>》_剧本评估报告.pdf`
- English input: `<Title>_Script_Evaluation.md` & `<Title>_Script_Evaluation.pdf`

Both tracks use **6 clean sections**, with **Sections 3–6 branching strictly by track**:

### 一、稿件信息与评估前提

- 剧名 / 稿件阶段（大纲/初稿/修改稿/定稿）/ 定位与类型 / 篇幅与场次统计
- **完整度与受限维度声明**：明确标注是否全稿通读；若为不完整稿件，列明受限评估项
- **一句话故事核（Logline）**：客观提炼当前稿件实际呈现的故事核

### 二、整稿总评与尼科尔五维量化评分

- 总分（XX / 100）与评级档位（S/A/B/C/D）
- 五维得分总表（维度 / 权重 / 实得 / 得分率 / 核心判词）
- 整稿综合判断（3–4 段连贯专业评述；Track B 首段直接落槌定性戏剧本体为何未成立，不兜圈子）

### 三、尼科尔五大维度深度诊断

按顺序展开 5 个维度：**STORY（XX / 30）** → **CHARACTERS（XX / 25）** → **CRAFT（XX / 20）** → **VOICE（XX / 15）** → **MEANING AND MAGIC（XX / 10）**。

- **Track A**：用流畅的剧本医生口吻融合优点、病灶、原稿场次/台词证据与失分原因。
- **Track B**：禁止硬凑“有效表现”，也不在正文里罗列后台红牌审查表；直接解剖每个维度为何在电影本体层面失灵，所有论断绑定原稿典型场次/页码证据。

### 四、有效写法与必须保留的资产（Track A） / 可留作重写的创意种子（Track B）

- **Track A**：提炼 3–6 项当前稿件最具价值的亮点（高光场次、绝妙动作/台词、结构锚点），每项标注**具体场次/台词原文**及**下一稿必须守住它的原因**。
- **Track B**：标题改为**《四、可留作重写的创意种子》**。禁止硬凑 3–6 条写法亮点；仅保留 1–2 枚真正具备电影潜力的原始意象或冲突种子，若全稿无有效种子则如实声明“当前版本无成片级保留段落，建议彻底清零重构”。

### 五、核心病灶与场次/台词证据清单

- **Track A**：按严重程度列出 3–5 项最影响故事成立度与阅读体验的病灶，每条包含：**病灶定性**｜**原文定位（场次/页码/台词）**｜**损害机制**。
- **Track B（本体病灶锁死规则）**：**严格限定在 2–3 条本体级一级病灶**，第一条必须直击导致剧本不成立的根本原因（如“以科普讲义与说教替代戏剧冲突”“角色全面沦为观点传声筒”“全片缺失可视听的对抗引擎”）。**禁止在此处下沉讨论任何修补级细节**（如“某场发动偏晚”“台词口径略不一致”“道具衔接疏漏”“批注未删”或“结尾偏满”）。

### 六、下一稿分级修改路线图（Track A） / 从零立戏前置门槛（Track B）

- **Track A（标准手术路线图）**：
  - **P0 — 结构与核心根基（必须最先动）**：决定故事能否成立的根基问题；写清**先改这里的原因**（为何阻塞下游）与**可落地的修改方向**。
  - **P1 — 人物弧光、冲突与节奏（第二轮改）**：在 P0 稳定后推进的人物、关系与中段张力优化。
  - **P2 — 场次精简、台词与视听打磨（最后润色）**：局部场次裁剪、台词去解释化与潜台词提升。
- **Track B（红线熔断：彻底取消 P1 与 P2）**：
  - 标题改为**《六、从零立戏前置门槛（Rebuild Gate）》**。
  - 开篇一句明确熔断声明：“由于现稿的戏剧引擎未成立，任何局部场次微调、删减批注、统一台词口径或校对道具细节均无意义；下一稿请搁置现稿结构，在动笔写第一场戏前，先用一页纸完成以下核心重建任务。”
  - 列出 **3–4 项不可跳过的从零立戏前置动作**：① 钉死唯一核心行动主角与不可拖延的现实赌注；② 设立势均力敌、立场自洽的外部对抗力量；③ 把原有论文/概念/设定拆解为人物被迫行动与试错的具体冲突（说明哪些旧大段必须整块剥离）；④ 给出一页纸故事核与三幕行动检验标准（满足什么条件才允许重新落笔写分场）。

---

## Host Capability Graceful Degradation

- **Full file + PDF tools available**: Write the `.md` file and render the `.pdf` file cleanly (matching typography, readable tables, clear section hierarchy, page breaks where appropriate).
- **File write available, PDF tool unavailable**: Write the `.md` file, state clearly that the current host environment lacks PDF export, and provide the ready-to-export Markdown file.
- **No file tools available (chat-only host)**: Output Part 1 (Executive Summary) first, followed immediately by the complete 6-section report inside a single copyable Markdown code block so the user can save as `.md` or export to PDF locally.
