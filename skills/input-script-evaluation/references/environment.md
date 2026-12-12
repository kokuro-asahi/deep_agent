# 运行环境

技能 ID 为 `input-script-evaluation`，界面显示「影谱剧本评估」。物理目录
`skills/input-script-evaluation/` 映射为沙箱只读目录 `/skills/input-script-evaluation/`。
`AGENT_SKILLS_PATHS=skills` 自动发现，`SANDBOX_ENABLED=true` 提供脚本执行与文件交付。
本技能由主 Agent 完成审读，复用现有 `execute` 和 `publish_sandbox_files`。

## 依赖与资源

Python 3.10+。先在当前会话沙箱检查 `python3 -c 'import reportlab, pypdf, PIL'`。
依赖宜预装在沙箱镜像；缺少时在当前沙箱执行：

```bash
python3 -m pip install --user --timeout 10 --retries 1 --index-url https://mirrors.cloud.tencent.com/pypi/simple -r /skills/input-script-evaluation/requirements.txt
```

安装失败时说明阻塞，不转到 API 服务器渲染。字体、授权和封面素材均随包上传，
渲染不需要外网服务或另一个技能。包体约 24 MiB；同时选中的技能合计受
`SANDBOX_SKILLS_MAX_BYTES` 限制（默认 64 MiB）。同时选择本技能、尼科尔评估和
故事评分会超过默认预算，按本次评估口径选择所需技能。

## 输入与交付

上传的 PDF、DOCX、DOC 复用系统 `parsed_document` 正文及页码或内容块索引，
不重复解析，不把提取失败的扫描页当成空剧情。虚构样例仅供格式验证。

报告 Markdown、PDF、清单均保存到 `/workspace/script-evaluation/` 等当前会话工作区。
资源目录 `/skills` 只读，不在那里保存报告。主 Agent 编写 Markdown；生成器通过
程序序列化交付 JSON，无需模型生成 JSON。若模型侧另需抽取结构化数据，使用
`with_structured_output` 与类型 schema，验证通过后再由程序序列化。

CLI 成功时标准输出仅为一份 JSON，包含 `status`、`path`、`pages`、`total_score`、
`grade`、`track`、`manifest_path` 和两份 `files`；待评报告 `total_score` 为 `null`。
`version: 1` 清单同时列出 Markdown 和 PDF，检查后调用 `publish_sandbox_files`
发布真实下载链接。错误写入标准错误流，非零退出时不得声称生成或交付成功。

PDF 与清单均使用新路径，不覆盖历史版本；可用 `--manifest` 指定新清单路径。
修改技能后重启后端，并在新建对话时选择；已有沙箱不会热更新技能资源。
