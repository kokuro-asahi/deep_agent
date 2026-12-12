# 运行环境

技能 ID 保持 `input-lab-screenwriting`，界面显示「影谱 · 电影剧本创作」。
物理目录 `skills/input-lab-screenwriting/` 映射为 `/skills/input-lab-screenwriting/`。
`AGENT_SKILLS_PATHS=skills` 自动发现。启用 `SANDBOX_ENABLED=true`。
长稿／多集正文自动分派需 `SUBAGENTS_ENABLED=true`；短稿或单场仍可由主 Agent 直接完成。
`SUBAGENT_CONCURRENCY` 决定每个后端进程的同时执行数，主 Agent 会收到实际配置的上限。
按[并行写作](parallel-writing.md)主动同轮派发多个已就绪的独立任务，批次大小不固定。
脚本只依赖 Python 3.10+ 标准库，无需安装第三方包。

项目路径与输入、输出均在 `/workspace`。例如：

```bash
python3 /skills/input-lab-screenwriting/scripts/project.py /workspace/screenwriting/新项目 status
python3 /skills/input-lab-screenwriting/scripts/project.py /workspace/screenwriting/新项目 save setup /workspace/screenwriting/setup-draft.md --source "本轮用户点子"
python3 /skills/input-lab-screenwriting/scripts/project.py /workspace/screenwriting/新项目 publish setup@v001
```

`save` 保存不可变版本，并在项目 `deliveries/` 生成新的 `version: 1` 文件清单。
`publish` 为已有版本生成新清单，不改变文本或确认状态。返回 JSON 中的 `manifest_path`
交给 `publish_sandbox_files`，以其返回的真实下载链接交付。`file` 本身只是内部路径。
不要为同一版本重新保存一份内容来获取下载链接；直接用 `publish`。

从上传 PDF、DOCX、DOC 的 `parsed_document` 读取正文，按已有场次、章节或内容块定位，
不把上传文件存在当作已经阅读。缺少可读正文时索取文字版。
正式 PDF／DOCX 需要另有可用排版工具并按成稿规范验证；没有时交付 Markdown／Fountain
可编辑源，说明分页尚未验证。示例 PDF 不是通用排版器。
修改技能后重启后端，在新对话选择；已有沙箱不会热更新。
