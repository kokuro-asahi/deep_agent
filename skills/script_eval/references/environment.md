# 运行环境

保留整个技能目录，包括中文字体和封面资源。会话技能 ID 继续使用
`yingpu-script-evaluation-agent`，不改变已有会话保存的 ID。宿主物理目录
`skills/script_eval/` 在沙箱映射为 `/skills/yingpu-script-evaluation-agent/`。

- `AGENT_SKILLS_PATHS=skills`：由现有注册器发现，前端技能选择器自动展示。
- `SANDBOX_ENABLED=true`：主 Agent 在沙箱执行渲染并通过现有文件发布工具交付。
- `SUBAGENTS_ENABLED=true`：六席使用六个独立 `reviewer` 子任务。
  `SUBAGENT_CONCURRENCY` 控制同时执行的数量，默认 4，不必为了六席改成 6。
- `SANDBOX_SKILLS_MAX_BYTES`：所有选中技能的文件合计大小上限，默认 67108864（64 MiB）。
  本技能含字体约 22 MiB，多技能同时选择时需预留总量。

## 依赖安装

Python 3.10+，依赖见技能根目录 `requirements.txt`。依赖必须安装在实际执行脚本的
沙箱 Python 中；安装在 API 服务器上不会给沙箱安装。本项目的 AGS 环境已验证以下命令，
下载源与独立沙箱镜像构建时使用的公开源一致；默认 PyPI 源在该环境曾连接超时：

```bash
python3 -m pip install --user --timeout 10 --retries 1 --index-url https://mirrors.cloud.tencent.com/pypi/simple -r /skills/yingpu-script-evaluation-agent/requirements.txt
```

也可在独立沙箱镜像构建时预装同一份依赖。迁移到其他网络环境时使用其可用的下载源。
字体和品牌资源随技能上传，依赖安装完成后渲染不需要额外网络服务。

## 评审与文件交付

主 Agent 将稿件全文和报告 JSON 写到 `/workspace`。六席可读取父会话已授权的技能，
但只允许读取任务描述中明确提供的工作区输入，在本席子任务目录保存评审结果。
`agents/screenwriting-evaluator/AGENT.md` 由评委作为说明读取，不注册新的子 Agent 类型。

PDF 脚本接受输入 JSON 和新 PDF 路径，自动在 PDF 同目录生成 `<文件名>.manifest.json`，
可用 `--manifest` 指定其他新清单路径。成功输出包含 `status`、`path`、`pages`、
评分、`manifest_path` 和 `files`。清单采用项目的 `version: 1` 文件交付格式。
工作区内的清单交给 `publish_sandbox_files`，由现有私有 COS 和鉴权下载机制交付。

更改技能和后端配置后重启后端。用新会话选择该技能；已有沙箱不会热更新技能文件。
本技能不注册服务器 Python 工具，也不读取宿主 `.env` 或接收存储凭证。
