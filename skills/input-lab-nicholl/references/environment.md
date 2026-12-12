# 运行环境

技能 ID 保持 `input-lab-nicholl`，界面显示「尼科尔剧本评估」。
物理目录 `skills/input-lab-nicholl/` 映射为 `/skills/input-lab-nicholl/`。
`AGENT_SKILLS_PATHS=skills` 自动发现；`SANDBOX_ENABLED=true` 提供脚本执行与网页文件交付。
评估由主 Agent 完成，不要求子 Agent。

## 依赖和资源

Python 3.10+。在沙箱检查 `python3 -c 'import reportlab, pypdf, PIL'`，缺少时安装：

```bash
python3 -m pip install --user --timeout 10 --retries 1 --index-url https://mirrors.cloud.tencent.com/pypi/simple -r /skills/input-lab-nicholl/requirements.txt
```

Pillow 是渲染组件的直接依赖。字体、授权和封面图均随包上传，无需其他技能或外网渲染服务。
技能包约 32 MiB；所有同时选中的技能合计受 `SANDBOX_SKILLS_MAX_BYTES` 限制（默认 64 MiB）。

定稿 Markdown 必须放在 `/workspace/nicholl/` 等当前会话工作区，PDF、清单也在 `/workspace`。
生成器会在终端错误流输出组件诊断，标准输出仅为成功 JSON，含 `status`、`path`、`pages`、
`manifest_path` 和 Markdown、PDF 两份 `files`。检查后用 `publish_sandbox_files` 发布清单。
PDF 和清单须用新路径，可通过 `--manifest` 指定清单。
虚构样例仅供测试，不能当作用户稿件的评估结论。
修改技能后重启后端，在新对话中选择；已有沙箱不会热更新资源。
