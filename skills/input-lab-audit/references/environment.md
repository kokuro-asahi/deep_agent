# 运行环境

物理目录 `skills/input-lab-audit/` 映射为沙箱只读目录
`/skills/input-lab-audit/`。技能 ID 保持 `input-lab-audit`，
界面显示「电影剧本内容合规审核」。`AGENT_SKILLS_PATHS=skills` 自动发现技能。

启用 `SANDBOX_ENABLED=true`。主 Agent 完成审读后用 `submit_film_audit` 提交报告对象，
程序校验并保存 JSON，再在沙箱渲染；工作文件写入
`/workspace/film-audit/`。PDF、Word 复用上传消息里的系统解析正文，扫描件不自动 OCR。
本次接入保留原审读基线、评分和报告模板；运行环境适配不代表对法规重新核验。

## 依赖和字体

Python 3.10+，依赖预装在沙箱镜像。缺少时在当前沙箱安装：

```bash
python3 -m pip install --user --timeout 10 --retries 1 --index-url https://mirrors.cloud.tencent.com/pypi/simple -r /skills/input-lab-audit/requirements.txt
```

默认随包中文字体及授权支持离线渲染，不必下载品牌字体。
品牌字体是可选项，需使用时将有权使用的文件放在 `/workspace/fonts/`，通过 `--font`、
`--bold-font`、`--title-font` 指定；不要修改只读的 `/skills` 或依赖服务器用户目录。

成功 JSON 返回 `status`、`pages`、`total_score`、`coverage`、`grade`、`manifest_path` 和 `files`。
范围受限的报告 `total_score` 为 `null`。检查后交给 `publish_sandbox_files` 发布。
支持 `--manifest` 指定新清单路径，PDF 和清单均不会覆盖已有文件。
修改技能后重启后端并在新对话中选择；已有沙箱不会热更新。
