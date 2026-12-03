---
name: yingpu-script-evaluation-agent
description: 评估电影剧本、电影故事大纲和电影项目策划案。用六席独立评审分析稿件质量、改进方向、继续开发价值和立项条件，交付影谱版式 PDF。
---

# 影谱剧本评估agent

只按电影剧本、电影故事大纲或电影项目策划案口径评估。以用户提交的完整稿件为依据，先评价故事、人物、结构和观众体验，再判断稿件的继续开发价值和当前立项条件。

开始评估需要稿件和稿件类型。按 [评估流程](phai-original.md) 组织六席独立评审，每席核查稿件形态和故事底线，评定 10 项。按[评分体系](references/scoring-system.md)用剧作本体分和稿面风险分判定文本达标，综合分反映项目整体表现及亮点。用户提供的改编 IP 信息作为项目备注。主创和演员信息无需提供。

宿主能建立独立评审上下文时，将 [评估助手说明](agents/screenwriting-evaluator/AGENT.md)、原始稿件、指定席位和评估依据交给对应评审。六席提交前分别审读和评分，全部提交后由主评汇总。

主评按 [报告规约](references/chief-evaluator.md) 写一句话总评，汇集六席各自的一句话意见和完整评估内容，提出从整稿方向到具体场次或段落的改写建议，用 [PDF 渲染脚本](scripts/render_report.py) 交付一份完整 PDF。首页展示直白简明的判断，完整结论和依据放在后续页。

## 本项目执行方式

本技能的会话 ID 为 `yingpu-script-evaluation-agent`，沙箱只读目录为
`/skills/yingpu-script-evaluation-agent/`。本文中的相对链接均相对此目录。
使用 `write_todos` 记录收稿、六席评审、主评核对、渲染与交付的进度。

1. 读取完整稿件，保留页码、场次或章节定位。PDF 优先读取上传消息中
   `parsed_document` 指向的解析正文；长文分批补读，不用摘要代替全文。
   将可供六席完整读取的文本保存到 `/workspace/materials/`，保留定位信息。
   DOCX 等未解析格式由主 Agent 用 `execute` 提取为文本，检查提取完整性后再分派。
2. 用六次独立的 `task(description, subagent_type="reviewer")`，分别指派编剧、导演、
   制片、宣传、市场、目标观众视角。互不依赖的六次调用可同轮发起，超过并发上限时由队列排队。
   不把其他席位的评分或意见交给尚未提交的评委。
3. 每次任务描述必须写明：本次稿件类型、指定席位、用户要求、原始全文的 `/workspace/`
   完整路径，并要求先读取以下文件（均在当前技能目录内）：
   `agents/screenwriting-evaluator/AGENT.md`、`phai-original.md`、
   `references/evaluator-roles.md`、`references/scoring-system.md`。
   使用完整 `/skills/yingpu-script-evaluation-agent/...` 路径。
   含空格的稿件路径用反引号包围；目录授权以 `/` 结尾。
   `AGENT.md` 是评审说明，调用的子 Agent 类型仍为 `reviewer`。
4. 要求各席将完整意见和评分 JSON 保存到系统给出的本席
   `/workspace/subtasks/<task_id>/` 目录，包含底线判断及依据、十项整数分、
   十项 `score_reasons`、一句话意见和长评；最终回复只给摘要及文件路径。
   主评检查六次任务的状态，并逐份读取返回 `files` 中的完整内容。
   缺席、缺项或超限时按原规约补齐或复核，不冒充六席独立评审。
5. 按报告规约汇总本次六席结果，保存新的 UTF-8 JSON，例如
   `/workspace/script-evaluation/report-data.json`。保留全部 60 条评分理由。
6. 主 Agent 用 `execute` 检查渲染依赖：

   ```bash
   python3 -c 'import reportlab, pypdf, PIL'
   ```

   缺少时按[环境配置中的依赖安装](references/environment.md#依赖安装)在沙箱安装，
   使用本项目已验证的下载源。安装失败时报告具体阻塞；部署时可将依赖预装到沙箱镜像。
7. 主 Agent 在沙箱执行渲染，使用本次任务的新文件名：

   ```bash
   python3 -X utf8 /skills/yingpu-script-evaluation-agent/scripts/render_report.py /workspace/script-evaluation/report-data.json /workspace/script-evaluation/report.pdf
   ```

   子 Agent 没有 `execute`，不承担依赖安装、PDF 渲染或最终发布。
8. 检查退出码及返回 JSON 的 `status="succeeded"`，核对 PDF 页数、评分、达标结论和
   报告内容。脚本同时生成 `report.manifest.json`，其路径在 `manifest_path` 中返回。
   调用 `publish_sandbox_files(manifest_path=实际返回的路径)`，以发布工具返回的真实链接交付
   PDF，并附本次结论摘要。脚本输出的本地路径本身不算完成网页交付。

部署和迁移配置见 [环境配置](references/environment.md)。
