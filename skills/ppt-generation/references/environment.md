# 环境配置

本技能通过 `scripts/tools.py:get_tools()` 注册 `submit_presentation`。工具按渲染器现有
Pydantic Schema 校验内容并保存 JSON，再通过主 Agent 的 AGS 沙箱执行 `scripts/render.py`。
新建会话选择 `ppt-generation` 后，首次创建沙箱时上传选中 Skill 包；同一实例跨 Run 复用。
销毁重建后重新上传。独立脚本仅依赖 Python 环境，不导入服务器 `app`，也不读取 `.env`。
MCP 知识库保留原有服务器工具调用，不受本次迁移影响。

## 沙箱镜像

- Python 3.10+、pip，`scripts/requirements.txt` 中的 python-pptx、Pydantic、httpx 及其依赖。
- PDF 预览需要沙箱内安装 LibreOffice Impress 和中文字体，例如 `libreoffice-impress fonts-noto-cjk`。
- 建议把这些依赖打入自定义沙箱镜像。当前实例缺少 Python 包时，可按 SKILL.md 在沙箱安装，
  但 rootfs 中的安装不会跨实例保留。缺少 LibreOffice 时仍交付 PPTX，预览标记不可用。
- PPTX、PDF、输入 JSON 和 manifest 均写入挂载 COS 的 `/workspace`。LibreOffice 的临时
  profile 使用 `/tmp`，不会写入只读 Skill 目录。

## 配置和凭据

服务器将以下公开选项写入上传包内的 `runtime.json`：PPT 功能开关、字体名称、预览开关、
LibreOffice 命令和转换超时、允许访问的 COS 图片主机名。不会包含 COS、模型或 MCP 密钥。

`PPT_GENERATION_ENABLED` 默认 true；需要同时开启 `SANDBOX_ENABLED` 并使用 DeepAgents。
`PPT_FONT_NAME`、`PPT_PREVIEW_ENABLED`、`PPT_PREVIEW_COMMAND`、`PPT_PREVIEW_TIMEOUT_SECONDS`
现在控制沙箱内渲染。PPT 配图优先使用生图返回的 `/workspace` 路径，直接读取私有图片；
旧的配置 COS 桶 HTTPS URL 仍兼容，禁止重定向，单图最多
20MB、2000 万像素。生图继续使用服务器上的 `generate_image` 接口。

## 文件交付

脚本打印包含 `manifest_path` 的 JSON；主 Agent 随后调用通用 `publish_sandbox_files`。
交付工具读取当前 Session 的清单与文件元信息，同步 `/workspace`，确认挂载 COS 对象存在后，
向模型返回交付回执，由后端向客户端提供下载地址，不下载、重传原文件，不渲染 PPT、不启动转换程序。
挂载桶、地域、路径模式由服务器 `SANDBOX_COS_BUCKET`、`SANDBOX_COS_REGION`、`SANDBOX_COS_PATH`
配置；`.env` 路径例如 `data/{reuse_key}`，对应控制台的 `data/${reuse_key}`。
后端 COS 凭据需要挂载桶的读取权限，长期密钥始终留在服务器。

manifest 格式为 `{"version":1,"files":[{"path":"/workspace/result.pptx"}]}`。
PPT 可带 `slide_count`、`theme`、`theme_name`，预览可带 `preview_status=ready` 和
`preview_path`（沙箱内 PDF 路径）。最多八个文件，单个原文件不超过 100MiB，PDF 预览不超过
50MiB；拒绝目录穿越和指向工作区外部的符号链接。预览交付失败时不影响 PPT 文件交付。

交付结果沿用原 `files` 协议，通过 SSE、JSON 和消息历史呈现文件卡片。PDF 预览使用
需要登录的 `/v1/artifacts/sandbox/...` 接口；服务器只代理已交付的 PDF，不执行 LibreOffice。
原文件下载时重新生成短期 COS 签名地址；历史卡片保存应用相对路径。交付后如需保留旧版本，
请生成到新的目录或文件名；覆盖已交付文件时旧卡片会提示重新交付。

更新 Skill、镜像或配置后重启后端。没有沙箱执行能力的子 Agent 只返回内容草稿，由主 Agent
完成制作；关闭沙箱后不回退到服务器生成 PPT。
