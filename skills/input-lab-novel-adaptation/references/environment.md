# 运行环境

技能 ID 为 `input-lab-novel-adaptation`，界面仍显示「小说影视化分析报告」。
原导入包使用中文 `name`；接入时改为与目录一致的 ASCII ID，避免技能命名兼容问题。
若旧会话已保存中文 ID，应新建对话选择本技能。资源在只读的
`/skills/input-lab-novel-adaptation/`，工作文件在 `/workspace/input-lab-novel-adaptation/project-001/`。

`AGENT_SKILLS_PATHS=skills` 自动发现；生成文件需要 `SANDBOX_ENABLED=true`。
`SUBAGENTS_ENABLED=true` 且角色可用时优先使用 `reviewer`、`writer`。否则按 SKILL.md 第四步由主 Agent 补齐，披露实际评审方式。示例中的 `project-001` 代表当前项目 ID。

## 子任务交接

主 Agent 先将已读原文、章节索引、公开来源和分型结论保存为明确的 `/workspace/` 文件。
公开数据使用系统现有搜索工具核查，保留来源链接及查询日期；找不到标「暂无」。
报告只依据已读材料，搜索结果不能替代原作。

调用 `task(description=JSON字符串, subagent_type="reviewer")`，例如：

```json
{
  "version": 1,
  "objective": "依据原作与赛道分型库，独立核查影视改编潜力、证据和材料覆盖范围",
  "inputs": [
    {"path": "/workspace/input-lab-novel-adaptation/project-001/material.md", "purpose": "原作正文及章节索引"},
    {"path": "/workspace/input-lab-novel-adaptation/project-001/research.md", "purpose": "公开数据、链接及初步分型结论"}
  ],
  "outputs": [
    {"id": "diagnosis", "path": "diagnosis.md", "acceptance": ["核对主次分型及反面定义", "给出定位证据、阅读缺口和改编判断"]}
  ],
  "constraints": ["读取已启用技能中的 references/赛道分型定义.md", "不能将公开简介当作已阅读全文"]
}
```

等待任务完成，读取 `files` 中的完整诊断，再以 `subagent_type="writer"` 建立后续任务。
其 `inputs` 明确列出原文、公开来源、实际返回的诊断路径；`outputs` 交付 `report.md`，
验收标准写明按 `references/report-format.md` 完成一至十板块、引用定位及来源、标记未知数据。
输入不能只在说明文字中提及；结构化任务只有 `inputs` 授予工作区文件读取权限。
所有子任务成果写在各自 `/workspace/subtasks/<task_id>/`，完成时更新系统 `progress.json`。
主 Agent 读取、核验后将正式 Markdown 保存到 `/workspace/input-lab-novel-adaptation/project-001/评估报告/`。

## 依赖与 Word 交付

Python 3.10+。无需 pandoc、服务器工具或其他技能，缺少依赖时在当前沙箱安装：

```bash
python3 -m pip install --user --timeout 10 --retries 1 --index-url https://mirrors.cloud.tencent.com/pypi/simple -r /skills/input-lab-novel-adaptation/requirements.txt
```

主 Agent 执行 `scripts/render_report.py`，从正式 Markdown 生成 Word，自动处理宋体五号、
标题加粗、统一两字符首行缩进、列表编号保留及表格边框／不缩进。
Word 指定宋体，由阅读器使用其可用字体显示；本技能不声称已验证最终打印分页。
成功 JSON 返回包含 Markdown、Word 两份文件的 `manifest_path`，交给 `publish_sandbox_files`。
输出和清单不会覆盖已有文件；`--manifest` 可指定其他新清单路径。
修改技能后重启后端并在新对话选择；已有沙箱不会热更新。
