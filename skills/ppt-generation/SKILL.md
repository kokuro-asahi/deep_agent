---
name: ppt-generation
description: 根据用户需求制作可编辑的 PowerPoint 演示文稿，支持文字要点、图文排版和演讲者备注，生成并交付可下载的 .pptx 文件。适用于产品介绍、工作汇报、方案展示等 PPT 制作请求。
---

# PPT 生成

主 Agent 使用 `execute` 在沙箱运行本技能的 `scripts/render.py`，生成 `.pptx` 和可选 PDF，
再调用 `publish_sandbox_files` 交付下载卡片。脚本不注册为服务器工具，不依赖服务器 `app` 模块。
子 Agent 可帮助组织内容，在自己的 `/workspace/subtasks/<task_id>/` 目录保存大纲或逐页 JSON，
返回摘要和文件路径；主 Agent 先读取检查，再执行渲染脚本和最终文件交付。

## 执行流程

1. 使用文件工具将输入 JSON 写入 `/workspace/ppt-input.json`，包含 `title`、`slides` 和可选 `theme`。
2. 首次运行前检查依赖：`python3 -c 'import pptx, pydantic, httpx'`。
   如果缺少依赖，在沙箱执行 `python3 -m pip install --user -r /skills/ppt-generation/scripts/requirements.txt`。
   同一实例无需反复安装；安装失败时如实说明，不改在服务器执行。
3. 通过 `execute` 执行：

   ```bash
   python3 /skills/ppt-generation/scripts/render.py --input /workspace/ppt-input.json
   ```

   可用 `--output-dir /workspace/presentations/my-deck` 指定输出目录。
4. 检查命令退出码和 JSON 中的 `status`。成功后读取其 `manifest_path`，调用
   `publish_sandbox_files(manifest_path=返回的路径)`。
5. 以交付工具返回的真实文件链接为准。只有本地路径或脚本输出，尚未完成网页文件交付。

输入示例：

```json
{"title":"季度汇报","theme":"business","slides":[{"layout":"cover","title":"季度汇报"},{"title":"工作成果","bullets":["完成主要目标"]},{"layout":"closing","title":"谢谢"}]}
```

## 内容和交付要求

- 根据用户要求组织页数、大纲及逐页内容，再执行脚本。封面和结束页需要显式放进 `slides`，脚本不会自动加页。
- 制作包含内容组织、配图、排版和交付的多步骤文稿时，使用可用的 `write_todos` 维护实际计划及完成状态，让用户看到当前步骤；简单修改不必为了展示而编造计划。
- 使用 16:9 模板。`theme` 可选 `business`（商务蓝，适合工作汇报）、`forest`（自然绿，适合教育和生活方式）、`sunset`（暖橙，适合产品与创意展示）、`ink`（黑金，适合简洁正式的展示）。优先遵循用户指定风格，否则按内容选择，默认商务蓝；各主题包含封面装饰、背景层次、正文卡片和统一配色。
- 版式支持 `cover`（封面）、`bullets`（文字要点，默认）、`image`（左文右图）、`closing`（结束页）。每份 1–50 页，每页最多 6 条要点。标题控制在 80 字以内，要点每条最多 160 字，优先写短句；详细解释放入 `notes` 演讲者备注。
- 每页必填 `title`，可选 `layout`、`subtitle`、`bullets`、`notes`。`image` 页还必须提供 `image_url`，优先填生图工具返回的 `images[].path`（`/workspace` 图片路径）；其他版式不接受图片。
- 除用户明确要求纯文字或无需插图外，主动考虑为产品、场景、概念等适合视觉表达的关键页配图；`generate_image` 可用时，通常选择 1–3 页，各调用一次生图工具（`n=1`）。提示词说明本页主题、统一视觉风格、横向构图和配色，避免让图片承担大段正文或需要准确核对的数据。用户另有配图数量或风格要求时按其要求执行。
- 配图生成后，从实际返回的 `images[].path` 取当前会话沙箱路径，将相应页面设为 `layout="image"` 并将路径填入 `image_url`，再执行脚本生成最终文稿并交付；不要把只生成图片当作完成 PPT。生成图片已保存在私有沙箱 COS，沙箱脚本直接读取路径，不要把网页登录下载地址传给脚本，也不要改成公开 URL。旧版当前 COS 桶的 HTTPS 图片仍可使用。不要编造路径或 URL；生图或读取失败时如实说明。生图工具未启用时不声称已生成插图。
- 文字密度超限时，缩短要点或拆分页面后重试，保留用户要求表达的关键信息。PPT 中的文字可编辑，图片按原比例放置。
- 成功结果中的 `files` 包含真实下载信息，`preview_status=ready` 表示 PDF 预览已就绪，前端可展开查看。简短告知已生成即可。预览不可用时如实说明仍可下载 PPT；生成或上传失败时不能声称文件已交付。只输出大纲不算完成文件交付。

部署、迁移或排查配置时阅读 [环境配置](references/environment.md)。
