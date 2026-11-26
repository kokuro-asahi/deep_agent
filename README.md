# Deep Agents Interface Backend

Phase-one backend for the Agent interface described in the attached API and technical documents.

## Scope

- `POST /v1/runs` for text/image/file conversations. With `stream=true` (default),
  returns HTTP `202` and `{run_id, user_id, thread_id, status: "running"}`;
  execution continues independently of the browser. `stream=false` retains the synchronous JSON response.
  - `GET /v1/runs/{run_id}/events` subscribes to persisted SSE output. Each event has an `id`;
    reconnect with `?after=<id>` or `Last-Event-ID` to replay only later events.
  - `GET /v1/runs/{run_id}` returns durable status and the final result. Both GET endpoints require
    login and run ownership; administrators cannot read other users' runs.
  - When `thread_id` is empty, provide either `agent_role` or `agent_prompt`.
  - `agent_role` must be one of `general_assistant`, `enterprise_policy_advisor`, `子健diy`, `director`, `cinematographer`, `art_director`, `screenwriter`, or `storyboard_artist`, or `null`.
  - The frontend starts with `general_assistant` (通用助手), also the default for a new chat. Skills remain opt-in; existing chats retain their saved role and skills.
  - When `agent_role` is `null`, `agent_prompt` is used as the Agent system prompt.
  - When `thread_id` is provided, it must already exist; unknown threads return `404`.
  - Role system prompts are loaded from `app/prompts/roles/*.md`.
- `GET /v1/threads/{thread_id}/messages` for reverse chronological Q&A pagination.
- Custom DeepAgents tools are registered from `app/tools.py`, including time lookup and Bocha web search.
- DeepAgents/LangGraph `PostgresSaver` stores model checkpoints in PostgreSQL.
- Business tables store API-facing data in PostgreSQL:
  - `app_users`
  - `auth_sessions`
  - `agent_threads`
  - `agent_runs`
  - `agent_messages`
  - `api_request_logs`
  - `agent_event_logs`
- Durable local background subagents with parallel execution, progress, cancellation, and parent-agent synthesis.

关闭、刷新页面、退出登录或切换会话只断开进度订阅，主 Agent 与子 Agent 会继续执行。
重新打开正在执行的会话时，消息接口返回 `active_run_id`；网页加载历史消息后从头回放该轮
已保存的进度，并继续订阅后续事件。网络中断时自动按最后的事件编号重连，不重新提交任务；
连续重连失败时保留运行状态并提供“重新连接”。后台任务继续持有原有的会话执行锁和沙箱保活，
同一会话同时提交另一轮仍返回 `409 SESSION_BUSY`。

执行由当前后端进程托管，进度存入 PostgreSQL 的 `agent_run_events`。服务停止或进程崩溃
仍会中断未完成任务；启动时仅把没有执行锁持有者的旧运行标记为失败，不自动重放外部操作。
若最后的 SSE 事件尚未保存或是旧任务，订阅可返回 `run.snapshot` 终态，客户端按状态和消息历史恢复结果。
本次接口调整要求前端与后端一起更新；使用旧版 POST SSE 的客户端需改为先提交、再 GET 订阅。

## Local Setup

DeepAgents is pinned to stable `0.7.35` (verified 2026-11-11), with compatible
LangChain/LangGraph dependencies. Upgrade, checkpoint validation, deployment and
rollback instructions: [DeepAgents migration](docs/migrations/deepagents-0.7.35.md).
On this host, use the dedicated `deepagent_0734` Conda environment; the old
`deepagent` Conda environment is shared with another application.

```bash
python -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
uvicorn app.main:app --reload
```

`bash start.sh` uses Conda environment `deepagent_0734` and port `8089` by default. Set `PORT=8083`
for the other instance, or `AGENT_PYTHON=/path/to/python` to select an interpreter.

## React frontend

前端源码位于 `frontend/`，使用 React 和 Vite，保留原有登录、账户管理、角色和技能配置、
SSE 对话、执行计划、搜索结果、图片和 PPT 预览。需要 Node.js 20.19+ 或 22.12+。
首次安装或修改前端后执行：

```bash
cd frontend
npm ci
npm run build
```

构建产物写入 `app/static/`，并随源码保存。原有 Uvicorn 启动命令和首页地址不变，
运行后端时无需 Node.js。Docker 使用多阶段构建自动安装和编译前端。
不要直接修改 `app/static/` 中的生成文件；更新 `frontend/src/` 后重新构建。

对话正文与执行详情分别展示。顶部摘要条显示当前步骤和完成数量，右侧执行栏按
“执行计划 / 子 Agent / 工具记录”分类，并可随时收起。桌面执行栏支持拖动左侧
分隔线调宽，双击恢复默认宽度，浏览器会记住宽度偏好。收起后右侧保留拖柄，向左
拖动即可展开；电脑窄窗口也可调宽，无需打开工作区文件。子任务卡片默认折叠，展开后
查看指令、进度、结果和附件；连续工具调用在正文中合并为记录入口。窄屏默认收起
执行详情，点击摘要或工具记录后以抽屉打开，支持按 Escape 关闭。状态同步失败时
保留已有子任务并自动重试，也可手动刷新。

右上角“工作区”的文件栏也可独立拖动左侧边界调宽，并记住自己的宽度。收起后可从
右上角边缘拖柄拉开，双击复位。点击文件可直接预览 Markdown、文本/代码、图片、MP4 和
PDF；Markdown 可切换阅读和源码视图。Office 等其他格式提供下载；目录中已有同名
PDF 时可打开该 PDF。文本仅读取前 256 KB，图片和 PDF 预览上限为 50 MB。
`GET /v1/threads/{thread_id}/files/preview?path=...` 返回预览信息，
`GET /v1/threads/{thread_id}/files/content?path=...` 读取图片/PDF，MP4 返回私有 COS 内联播放签名，支持浏览器 Range 播放；增加 `download=true`
可下载原文件。接口校验登录、会话归属及工作区路径，直接读取已保存的存储对象，
不会启动沙箱。修改后端后需重启服务（开发模式 `--reload` 会自动加载）。

管理员打开右上角“工作区”后，可在文件列表下方展开“对话摘要”，查看当前会话
所有已保存上下文版本的压缩摘要。支持按版本筛选、展开正文、
刷新和加载更早摘要；摘要按压缩事件去重，不会为继承同一摘要的每条 checkpoint
重复展示。没有触发过压缩的版本显示空状态，对话运行结束后自动刷新展开的摘要区。
`GET /v1/threads/{thread_id}/summaries` 在后端校验管理员身份和会话归属，普通账户返回
`403`；接口接受 `context_version`、`cursor` 和 `limit`（默认 20，最多 100），只读取
主 Agent 的摘要状态，不读取整段消息历史。历史摘要能否查看取决于对应 checkpoint
和摘要 blob 是否仍保留；旧序列化格式无法解码时单独提示该条记录。

主 Agent 和子 Agent 默认在有效输入上下文估算达到 **100,000 token** 时触发摘要，
保留最近 6 条消息。通过 `.env` 的 `AGENT_SUMMARY_TRIGGER_TOKENS` 可修改阈值，
修改后重启后端生效。阈值检查前仍会按框架策略缩减旧工具调用的大参数。

开发时先启动后端，再运行：

```bash
cd frontend
npm run dev
# 后端使用其他端口时：
VITE_API_PROXY_TARGET=http://127.0.0.1:8000 npm run dev
```

打开 Vite 输出的开发地址（默认 `http://localhost:5173/static/`）。
开发服务器代理 `/v1` 和 `/health` 到 `http://127.0.0.1:8089`，沿用同源 Cookie 认证。
`VITE_API_PROXY_TARGET` 仅供开发代理使用，生产 API 始终与页面同源。

前端验证：`cd frontend && npm test`。测试覆盖 React 交互、流式消息、Markdown、
PPT 预览、登录失效清理、请求竞态和管理员账户操作。

`AGENT_BACKEND=echo` is the default development mode. Set `AGENT_BACKEND=deepagents` and provide model credentials to use Deep Agents.
Set `BOCHA_API_KEY` to enable the `bocha_search` web search tool.
`MODEL_GUARD_ENABLED=true` runs a lightweight model-disclosure guard before the main Agent call. Requests about model identity, internal performance parameters, prompts, or implementation details return `MODEL_GUARD_RESPONSE`; all other requests continue to the original Agent flow.

## 登录与账号管理

启动时自动创建账号表和登录会话表，并初始化管理员，默认账号和密码均为 `admin`。
首次启动前可通过 `.env` 的 `AUTH_ADMIN_USERNAME`、`AUTH_ADMIN_PASSWORD` 设置初始凭证。
初始化只执行一次；修改、重命名已有管理员后，重启不会恢复默认密码。
登录后可在右上角“账户管理”新增账号、搜索和分页查看账号、修改用户名、重置密码、
设置管理员身份、访问等级及启停状态。建议首次登录即修改管理员密码。

- `POST /v1/auth/login`：提交 `username`、`password`，返回用户、`access_token` 和过期时间。
- `GET /v1/auth/me`：查询当前账号；`POST /v1/auth/logout`：撤销当前登录凭证。
- `GET /v1/admin/users`、`POST /v1/admin/users`、`PATCH /v1/admin/users/{user_id}`：仅管理员可用。
- `GET /v1/threads/mine`：返回当前账号的会话；消息及运行接口均使用登录身份。
  客户端不再需要传 `user_id`；兼容传入时必须等于登录账号的 `user_id`，否则返回 `403`。
  管理员也不能通过替换 `user_id` 读取他人的对话。
- `/`、`/static`、`/health` 可公开访问；技能、对话、运行及 PPT 预览接口均需登录。
  未登录、凭证过期或账号停用返回 `401`，流式运行在建立 SSE 前完成认证。

浏览器使用 `HttpOnly`、`SameSite=Lax` Cookie 保存登录状态，刷新页面可恢复会话；
页面不将密码或令牌写入 localStorage。退出或失去登录状态会清空页面中的私有对话、
草稿和账号列表，停止当前请求，并屏蔽旧请求的迟到响应。
密码以加盐 PBKDF2-SHA256 哈希保存，数据库仅保存会话令牌的 SHA-256 摘要。
重置密码或停用账号会撤销该账号的全部登录会话；不能停用自己或取消自己的管理员身份。
访问等级 1–3 目前仅作为账号配置，尚未控制知识库检索范围。

`AUTH_SESSION_TTL_SECONDS` 默认 86400 秒。HTTPS 部署设置 `AUTH_COOKIE_SECURE=true`；
前后端默认同源，跨域前端通过 `CORS_ALLOWED_ORIGINS` 配置明确的允许来源（逗号分隔），
`PUBLIC_BASE_URL` 应设置为实际对外地址。Cookie 名为 `deepagent_session`。
现有对话保留原 `user_id`，不会自动分配给新账号；迁移历史数据时需明确对应的账号。

API 客户端可以使用 Cookie 或 `Authorization: Bearer <access_token>`：

```bash
curl -c /tmp/deepagent-cookies.txt http://127.0.0.1:8000/v1/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"username":"admin","password":"admin"}'
curl -b /tmp/deepagent-cookies.txt http://127.0.0.1:8000/v1/threads/mine
```

测试：`python -m pytest -q`、`node tests/frontend.test.cjs`。
真实 PostgreSQL 验证：`python -m pytest -q tests/test_auth_postgres.py --auth-postgres`，
仅在临时独立 schema 中创建测试表并于结束时清理。

## 图片生成与参考图编辑

开启 `IMAGE_GENERATION_ENABLED=true` 后，主 Agent 的 `generate_image(prompt, n=1, reference_images=None)`
同时支持文生图和参考图编辑。用户可拖入图片后发送“把茶壶改成蓝色，保留形状、背景和构图”，
Agent 应将附件导入后的真实 `/workspace/...` 路径传入 `reference_images`，而非只复述图片内容。

未提供参考图时调用现有 `/images/generations`；有参考图时改用同一
`IMAGE_API_BASE_URL` 的 `/images/edits`，以 multipart 图片字节提交。
当前配置的 MiniMax-H3-Image 服务提供该编辑接口；切换其他模型或网关时需确认其支持编辑。
目标尺寸使用 `IMAGE_DEFAULT_SIZE`，请求超时由 `IMAGE_REQUEST_TIMEOUT_SECONDS` 控制，默认 600 秒。
生成请求不自动重试，避免请求已执行时重复生图。

工具一次接受 1–8 张参考图，每张最多 10 MiB、2000 万像素，支持 PNG/JPEG/WebP。
图片顺序与提示词中的图1、图2对应。会话文件只从已认证的当前沙箱读取，并拒绝符号链接；
子任务不直接读取主会话图片，参考图编辑由主 Agent 完成。生成结果返回的 `/workspace` 路径和
当前会话的登录文件链接均可作为参考图；旧的公开 COS 生成图片链接继续兼容。
不会向生图服务传递 COS 凭据或前端登录链接。

沙箱启用时，新图片直接保存到会话挂载的私有 COS，路径为
`/workspace/generated/images/<img_id>/generated-<n>.png`（扩展名按实际结果），
子任务图片保存于自身 `/workspace/subtasks/<task_id>/generated/images/`。
工具返回 `path`、登录下载 `url` 和内联 `preview_url`，聊天卡片和工作区文件列表均可查看。
上传后验证沙箱实际可读；遇到挂载负缓存时通过同一挂载修复。后续视频、剪辑和 PPT 优先使用 `path`。
预览和下载链接保存在历史消息中，访问时检查登录用户和会话，再生成短期 COS 签名，刷新页面不会丢失文件。
沙箱关闭时，生图仍兼容原有 COS 交付方式。已有公开文件和历史消息不自动迁移。
本地生图服务返回相对下载路径时，后端按配置的服务地址补全。
更新后需重启后端，以重新加载工具参数和 Agent 缓存。

完整参考图链路验收：

```bash
python scripts/check_reference_image_flow.py \
  --reference /path/to/reference.png \
  --prompt '参考上传的图片，把红色茶壶改成蓝色，保留形状、背景和构图，请实际生成新图。' \
  --output-dir /tmp/reference-image-flow
```

脚本验证登录上传、会话图片导入、Agent 实际传递参考图、编辑出图与 COS 下载，
结束后删除自己的源上传、回收自己的沙箱并停用测试账号，保留结果供核对。

## Wan 视频生成

开启 `VIDEO_GENERATION_ENABLED=true` 并重启后端后，主 Agent 可使用两套 Wan2.2 服务：

| 工具 | 用途 |
| --- | --- |
| `submit_image_video(image, prompt, parameters)` | 图片变为视频，默认 81 帧、16 FPS，约 5 秒 |
| `submit_audio_video(image, audio, prompt, parameters)` | 图片随已有音频说话或唱歌，音频最长 60 秒 |
| `get_video_status(task_id, wait_seconds=60)` | 按原任务等待；不传 task_id 列出当前会话最近任务 |
| `download_video(task_id)` | 下载已完成的 MP4、上传 COS，并在消息中展示播放器和下载链接 |

配置默认使用 `WAN_I2V_BASE_URL=http://10.1.80.12:9016` 和
`WAN_S2V_BASE_URL=http://10.1.80.12:9116`，地址不带 `/v1`，服务无需 API Key。
HTTP 请求绕过环境代理。素材来自当前主会话，需启用 `SANDBOX_ENABLED`；图片支持
附件或 `generate_image` 返回的 `/workspace/...` 路径，也兼容当前会话的文件链接和旧 COS URL，沿用当前图片输入的
10 MiB、2000 万像素限制。音频只接受当前会话的 WAV、MP3、M4A、FLAC、OGG 文件，
大小受附件上传限制和 Wan 的 64 MiB 上限共同约束。S2V 不提供文字转语音。

`parameters` 可设置 `size`、`frame_num`、`steps`、`seed`、`negative_prompt`、
`guidance_scale`、`shift` 和 S2V 的 `num_clip`。I2V 帧数必须为 4n+1（17–161），
S2V 为 4n（16–160）；想覆盖整段音频时省略 `num_clip`，单段预览才设为 1。
服务的 size 是面积预算，实际宽高以服务结果为准，帧率固定 16 FPS。

可直接上传图片后说“让这张图动起来，镜头缓慢推进，请生成视频”；
同时上传人物图和音频后说“让这个人物跟随这段音频说话，请生成视频”。
只有文字素材时，Agent 可先调用生图工具取得首帧，再提交图生视频。

任务的 `wan_...` 标识、服务根地址、远端 `video_...` ID、状态和交付结果持久保存于
`agent_video_jobs`，查询和下载只接受当前登录用户、当前会话的任务。
每个会话对每套服务同时保留一个在途任务，重复提交工具调用会返回已有任务。
生成期间每 10 秒查询一次，每次工具最多等待 60 秒；达到工具预算后可在同一会话继续询问。
关闭页面不会取消模型端任务；任务不会自动取消，也不会自动推送完成结果，需由 Agent 查询并交付。

POST 超时、5xx 或成功响应无法解析时，记录为 `unknown`，禁止自动重提。
维护方需在原服务核对任务，并为记录恢复 `video_id` 和真实状态；如果确认未创建任务，
才可将记录标记为 `failed` 后重新提交。查询和下载失败时保留原任务，只重试 GET。
MP4 下载上限由 `VIDEO_MAX_DOWNLOAD_BYTES` 控制（默认 512 MiB），新结果直接保存到
当前会话沙箱挂载的私有 COS，路径为 `/workspace/generated/videos/<wan_id>.mp4`。
不再使用公共视频前缀或生图的公开 ACL；`VIDEO_UPLOAD_PREFIX` 为旧配置，现已不用于新视频。
聊天卡片和工作区文件预览均支持播放视频。访问时校验登录身份，短期签名自动按访问重新签发。
生成完成后调用下载工具才会交付，内网 URL 不作为用户下载地址。

验证：`python -m pytest -q tests/test_video_generation.py`；
持久化、并发与隔离验证：`python -m pytest -q tests/test_video_jobs_postgres.py --video-postgres`，
后者仅使用临时独立 schema，结束后清理。

完整真实链路验收（会实际提交一次 2 步短视频推理）：

```bash
python scripts/check_video_flow.py --kind i2v --output-dir /tmp/wan-agent-i2v
python scripts/check_video_flow.py --kind s2v --audio /path/to/speech.wav --output-dir /tmp/wan-agent-s2v
```

脚本验证真实 Agent 的工具选择、附件导入、单次提交、持久化和 COS MP4 下载，
结束后删除自己的源上传、回收自己的沙箱并停用诊断账号，保留视频和验收报告。

## PPT 生成

`AGENT_BACKEND=deepagents` 时，新建会话勾选 `ppt-generation` 技能，使用专属
`generate_ppt(title, slides, theme)` 工具生成可编辑的 PowerPoint 文件，无需 MCP。
安装更新后的 `requirements.txt` 并重启后端后，可发送
“制作一份 5 页的产品介绍 PPT，包含封面、产品特点和总结”。

技能说明位于 `skills/ppt-generation/SKILL.md`；工具入口、页面模型和排版实现均位于
`skills/ppt-generation/scripts/tools.py`，通过 `get_tools()` 按会话选择加载。
未选技能的会话不会加载 PPT 工具。API 新建会话需传入 `active_skill_ids: ["ppt-generation"]`；
已有会话沿用创建时的技能选择。部署或迁移配置见技能的 `references/environment.md`。

- 技能默认不勾选；`PPT_GENERATION_ENABLED=true` 允许所选技能注册工具，设为 `false` 可全局关闭。
  使用 16:9 版式，支持商务蓝（`business`）、自然绿（`forest`）、暖橙（`sunset`）、黑金（`ink`）四种主题。
- 支持 `cover`（封面）、`bullets`（文字要点）、`image`（左文右图）、`closing`（结束页）。
- Agent 提交完整的逐页结构化内容，工具不会额外添加封面或结束页；每份 1–50 页，
  每页最多 6 条要点。文字保留为原生可编辑文本，`notes` 保存为演讲者备注。
- 文字密度超过版式容量时返回错误，Agent 应缩短要点或拆页，避免静默截断。
- 除用户要求纯文字外，技能会按内容为适合视觉表达的关键页考虑配图，通常生成 1–3 张主题一致的图片。
  先调用现有 `generate_image`，再将返回的 URL 填入 `image_url`，继续生成完整 PPT。
  优先使用生图工具返回的 `images[].path`，在沙箱直接读取私有图片，也兼容原配置 COS 桶的 HTTPS 图片。
  单图最多 20MB、2000 万像素；
  PNG、JPEG、WebP 等可解码图片会统一转换为 PNG 并按原比例放置。
- 文件上传沿用 `COS_SECRET_ID`、`COS_SECRET_KEY`、`COS_REGION`、`COS_BUCKET`、
  `COS_SCHEME` 以及现有 `IMAGE_UPLOAD_ACL`、分片和并发设置。
  对象前缀单独使用 `PPT_UPLOAD_PREFIX`（默认 `presentations`），无需生图 API 密钥。
- `PPT_FONT_NAME` 默认 `Microsoft YaHei`。字体不嵌入文件，打开 PPT 的设备需安装该字体，
  否则 PowerPoint 会使用替代字体。

生成成功后，流式接口发送 `artifact.created`，其中 `artifact.type="file"`，
`metadata` 包含 `url`、`file_name`、`mime_type`、`size_bytes` 和 `slide_count`。
JSON 接口和流式完成事件的 `artifacts` 字段也返回该产物。文件元数据保存在现有
assistant 消息中，无需数据库迁移；前端在实时回复、JSON 回复和历史消息中均展示下载卡片。
新生成的文件卡片支持直接展开 PDF 预览，在网页内翻页和缩放，原始 PPTX 仍可下载编辑。
前端通过 `/v1/artifacts/ppt-preview` 同源接口加载预览，兼容存储服务强制附件下载。
预览需要系统安装 LibreOffice Impress 和中文字体（Docker 镜像已包含），默认启用
`PPT_PREVIEW_ENABLED=true`，转换超时默认 90 秒。转换或预览上传失败时保留 PPT 下载，
并提示预览暂不可用。已有文件不会自动补生成预览。暂不支持任意模板导入或原生数据图表。

## Skills

### 后台子 agent 控制

`AGENT_BACKEND=deepagents` 时默认启用后台子任务。主 agent 可以分派研究、写作、
评审和通用任务，并行执行后等待结果、汇总回答。已有会话也可使用，无需重新创建。
用户只需发送原始需求；主 agent 自动拆分和分派，后端在下一轮模型调用前等待本批子任务结束，
自动收集结果供主 agent 检查、继续执行依赖任务并汇总交付，无需点击分派或汇总按钮。
页面仅在有子任务或加载错误时显示“子 agent 任务”面板，展示进度、执行计划、结果和文件，
不提供手动分派、取消或汇总操作。刷新或切换会话后恢复任务记录。计划与子任务共用高度受限的进度区，
对话消息和输入框分别布局，避免任务列表挤占或覆盖聊天内容。

分派与结果回传采用 DeepAgents 官方 `CompiledSubAgent` / `task` 接口；本地 PostgreSQL
`agent_subtasks` 队列提供任务记录、执行并发和租约管理。`task` 调用等待结果后，框架自动
生成对应 `ToolMessage`，主 agent 继续处理，没有额外的模拟用户消息或手动汇总步骤。
此实现不依赖 Agent Server，不实现官方 `AsyncSubAgent` 的远程通知、fork 或追加指令接口。
主 agent 的 checkpoint 格式不变；子任务使用独立上下文，角色提示词位于
`app/prompts/subagents/`，按类型显式选择工具与技能，不能创建嵌套子任务。
沙箱启用时，子任务只读明确分派的材料，在 `/workspace/subtasks/<task_id>/` 保存文档与中间文件，
返回摘要和经核验的 `files` 清单；研究与评审也可写自己的报告，但不能修改原稿。
子 agent 不提供 Shell，PPT 渲染和最终发布由主 agent 执行；沙箱关闭时保持原有文本返回方式。
详细设计、官方依据和运行边界见 [子 agent 设计](docs/architecture/subagents.md)。

```dotenv
SUBAGENTS_ENABLED=true
SUBAGENT_CONCURRENCY=4
SUBAGENT_MAX_PENDING=32
SUBAGENT_TIMEOUT_SECONDS=600
```

并行数按 API 工作进程计算；待处理配额按账号计算，包含排队、执行和取消中的任务。
每个子任务也受 `MAX_TOOL_CALLS` 约束。启动时自动创建任务表，无需安装新依赖。
排队任务在重启后继续调度；执行中任务若进程退出或失去租约会标记失败，不自动重放，
以免重复产生外部操作。主 agent 自动等待本次分派的任务结束并读取结果，再继续生成回答。
等待期间 SSE 每 15 秒发送心跳，页面持续更新子任务进度。
网络断开或父运行失败后，已提交的子任务仍可继续；重新进入会话查看任务，
后续对话可让主 agent 查询已有结果，不会自动重放失败的父运行。

账号停用后，执行器会自动停止相关任务。执行超时自动标记失败。
自动停止不回滚已生成文件或已发生的外部操作。

所有任务 API 都要求登录，并验证当前账号、会话和上下文；管理员不能读取其他账号任务。

- `GET /v1/subagents`：启用状态及可用类型。
- `GET /v1/threads/{thread_id}/subtasks`：最近 100 项任务。

主 agent 通过官方 `task` 分派，通过 `list_subagent_tasks` 查询已有任务。
任务 API 只提供查询。查询结果包括子任务的独立 token 用量；
父运行的 `usage` 保持仅统计父模型，避免重复计费展示。

验证：`python -m pytest -q tests/test_subagents.py`；真实数据库验证：
`python -m pytest -q tests/test_subagents_postgres.py --subagent-postgres`，
仅操作临时独立 schema。前端使用 `cd frontend && npm test && npm run build`。

### 企业规章制度知识库

新建会话选择角色 `enterprise_policy_advisor`（企业规章制度顾问），并手动勾选
`enterprise-policy` 技能。所有技能依然默认关闭。此技能提供制度检索、条款解释、
流程梳理和来源引用，不修改知识库。

后端通过 MCP Streamable HTTP 连接现有知识库的 `search_policy` 工具。
`POLICY_MCP_URL` 默认是 `http://10.1.80.12:9020/mcp`，对应该服务允许的 Host。
认证优先使用 `POLICY_MCP_TOKEN`；未设置时仅从 `POLICY_MCP_ENV_FILE` 指定文件读取
`MCP_AUTH_TOKEN`（本机默认使用现有知识库项目的 `.env`）。不向前端或模型提供令牌。
迁移部署时配置这三个变量；不要把令牌写入 SKILL.md。

依赖已加入 `mcp==2.2.0`。修改后需重启对话后端以加载角色和工具代码，刷新页面。

When `AGENT_BACKEND=deepagents`, local skills are discovered from the comma-separated
directories configured by `AGENT_SKILLS_PATHS` (default: `skills`). Those directories
must be inside `AGENT_FILESYSTEM_ROOT`, which defaults to the project root. Each skill
lives in its own directory and starts with a `SKILL.md` file:

```text
skills/
  your-skill-name/
    SKILL.md
    scripts/
    references/
    assets/
```

`SKILL.md` must begin with YAML frontmatter. DeepAgents uses the `name` and
`description` to discover relevant skills and reads the complete instructions only
when a skill is selected.

`skills/` is the shared-skill source directory. For reuse in another project
using this architecture, copy or mount the complete directory below that
project's `AGENT_FILESYSTEM_ROOT`, keep `AGENT_SKILLS_PATHS=skills` in its
`.env`, and restart the backend. A skill that needs a backend tool must also
provide `scripts/tools.py` with a `get_tools()` entrypoint; the backend loads
its named callables only when that skill is selected. See the skill's
`references/environment.md` for its non-secret configuration requirements.

```markdown
---
name: your-skill-name
description: What this skill does and when the agent should use it.
---

# your-skill-name
```

### 会话技能选择

`GET /v1/skills` 返回前端技能选择器所需的安全元数据：`id`、`name`、
`description` 和 `enabled_by_default`（当前全部为 `false`）。创建新会话时可在
`POST /v1/runs` 中提交 `active_skill_ids`：

```json
{
  "agent_role": "director",
  "active_skill_ids": ["your-skill-name"],
  "content": [{"type": "text", "text": "开始创作"}]
}
```

所选 skill IDs 会持久化到 `agent_threads.active_skill_ids`；同一 `thread_id`
后续始终沿用该配置。运行时会按所选 skill 集合创建并缓存独立的 DeepAgents
实例，未选 skill 不会进入该会话的 skill 发现范围。

## 前端 COS 附件导入

内置网页支持将文件或图片拖到输入框，以及粘贴截图；输入框工具区仅保留发送按钮。
添加后先显示待发送附件和上传状态，上传失败可重试或移除，全部上传成功后可单独发送附件或附加文字。
单条消息最多八个附件，普通文件最多 50 MiB，PNG/JPEG/WebP 图片最多 10 MiB。
切换对话、退出登录会清理待发送附件；发送后文件卡片会更新为本会话自己的访问地址。

内置网页通过需要登录的 `POST /v1/attachments` 接收 `multipart/form-data` 的 `file` 字段，
后端使用配置的 `COS_BUCKET` 作为上传暂存桶，返回 `type`、`url`、`file_name`、`mime_type`、
`size_bytes`、`source_file_id` 和 `expires_at`；网页将附件信息随消息提交到 `/v1/runs`。
源下载链接有效期一小时，过期时可点击重试重新上传。上传不依赖 `thread_id`，浏览器不接触 COS 密钥。
暂存对象位于私有的 `frontend-uploads/` 前缀，可按部署需要配置该前缀的生命周期清理规则。

前端先将文件上传到自己的私有 COS 桶，再在 `/v1/runs` 的 `content` 中提交
`file` 或 `image` 内容块。后端先创建或获取当前登录用户的会话，然后把附件导入
`SANDBOX_COS_BUCKET` 对应的会话挂载目录；首次带附件发送不需要预先申请 `thread_id`。
本流程要求 `AGENT_BACKEND=deepagents` 且 `SANDBOX_ENABLED=true`。

```json
{
  "stream": true,
  "agent_role": "general_assistant",
  "content": [
    {"type": "text", "text": "请分析这份材料并参考图片"},
    {
      "type": "file",
      "url": "https://frontend-123.cos.ap-shanghai.myqcloud.com/uploads/material.txt?<临时GET签名>",
      "file_name": "材料.txt",
      "mime_type": "text/plain",
      "size_bytes": 1024,
      "source_file_id": "frontend-file-123"
    },
    {
      "type": "image",
      "url": "https://frontend-123.cos.ap-shanghai.myqcloud.com/uploads/reference.png?<临时GET签名>",
      "file_name": "参考图.png",
      "source_file_id": "frontend-image-456"
    }
  ]
}
```

`file.url` 也接受字段别名 `download_url`。源桶必须提供有效的 HTTPS GET 签名链接，
其有效期应覆盖排队和导入时间；前端无需传 COS 长期密钥。
`ATTACHMENT_SOURCE_HOSTS` 配置允许读取的 COS 标准域名，多个用逗号分隔；
为空时默认允许 `COS_BUCKET` 在 `COS_REGION` 的标准域名。拒绝非允许域名、重定向和
含路径分隔符的文件名。已有普通外部图片 URL 仍沿用直接看图流程；带 `source_file_id`
的图片必须通过导入校验，允许来源桶的图片会自动导入。

单次最多八个导入附件；普通文件默认最大 50 MiB，可用 `ATTACHMENT_MAX_BYTES` 调整；
图片最多 10 MiB、2000 万像素，支持 PNG、JPEG、WebP，并校验实际图片内容。
后端流式下载源对象，校验大小和 SHA-256，以私有 ACL 存入会话目录：
`/workspace/uploads/<sha256>/<原文件名>`。相同会话内相同内容、同名文件复用目标对象；
同名文件内容改变时生成新路径。Agent 启动前确认沙箱实际读取的内容哈希一致，
已有挂载缓存未及时发现对象时会通过沙箱文件接口同步。

会话历史仅保存我们自己的文件路径和需要登录的稳定访问链接，不保存源签名或图片 Base64。
图片原件留在沙箱，同时以内联图片内容交给模型，视觉能力取决于配置模型。

### PDF 自动解析

默认启用 `PDF_PARSING_ENABLED=true`。用户发送 PDF 后，现有后台 Run 在附件导入完成后、
模型执行前调用腾讯云 OCR 异步多模态文档解析：
[`SubmitMultimodalDocParseJob`](https://cloud.tencent.com/document/product/866/139312) 提交任务，
[`DescribeMultimodalDocParseJob`](https://cloud.tencent.com.cn/document/product/866/139313) 查询结果。
上传接口仍立即返回；解析在发送消息后开始。内置网页显示解析中、已解析、部分页面失败或解析失败。
外部前端可监听 `attachments.parsing`、`attachments.parsed`、`attachments.parse_failed` 事件；
附件的 `parsed_document` 字段同样保存在消息历史中。

部署前需开通腾讯云多模态文档解析，并给服务凭证授予上述两个 API 的权限。
`PDF_PARSING_SECRET_ID` / `PDF_PARSING_SECRET_KEY` 留空时复用 COS 凭证；也可使用单独的解析凭证。
`PDF_PARSING_REGION` 默认为 `ap-guangzhou`，等待超时为 `PDF_PARSING_TIMEOUT_SECONDS=600`，
查询间隔为 `PDF_PARSING_POLL_SECONDS=3`。原文件采用当前会话 COS 副本的临时签名地址提交，
桶继续保持私有。应用的 50 MiB 上传限制仍生效；供应商页数限制详见接口文档。

如返回 `AuthFailure.UnauthorizedOperation`，说明当前凭证未获调用授权。
由腾讯云管理员为对应子账号/角色关联
[`tencent-pdf-parse-policy.json`](docs/architecture/tencent-pdf-parse-policy.json) 中的策略，
只允许提交和查询解析任务。这两个接口为操作级授权，`resource` 使用 `*`，不能限定为 COS 桶；
参见[腾讯云 OCR CAM 接口授权说明](https://cloud.tencent.com/document/product/598/107102)。
也可为解析服务单独配置 `PDF_PARSING_SECRET_ID` / `PDF_PARSING_SECRET_KEY`，保留原 COS 凭证。
`FailedOperation.UnOpenError` 则需要先在腾讯云控制台开通多模态文档解析服务。

实际联调可执行：

```bash
python scripts/check_pdf_flow.py --report /tmp/pdf-flow-report.json
```

脚本生成单页测试 PDF，验证上传、真实解析、模型读取解析正文，以及同一文件第二次发送时的
SSE 状态和 TaskId 复用；会产生相应云服务费用。使用独立临时 PostgreSQL schema 和短期沙箱，
退出时清理测试数据库、上传暂存文件和沙箱实例；会话 COS 测试副本和解析结果保留供核对。
报告不包含凭证、登录令牌或签名链接。

成功后立即下载临时结果包，将 Markdown、JSON、XML 和图片写入
`/workspace/parsed/<sha256>/tencent-multimodal-v1/result/`。模型收到解析结果路径，
按需搜索、分段读取 Markdown，图表问题再读取相应图片；原始 PDF 保留用于核对和下载。
JSON 保留供应商的结构和页码信息，模型只在存在可靠页码时引用来源；部分页面失败会明确提示资料缺失。
不会把整个 PDF、全部 Markdown 或所有图片直接塞进模型上下文，也不自动建立向量索引。

任务状态以私有 JSON 保存在沙箱 COS 桶的 `pdf-parser-jobs/` 前缀，按用户、会话、文件哈希和解析器版本隔离，
不包含源签名、结果临时 URL 或凭证。同一会话再次发送相同内容的 PDF 可复用结果；
等待超时、结果下载失败后，重发文件会继续查询已保存的 TaskId。
服务重启会中断当前 Run，重发相同文件可恢复解析任务；没有独立于 Run 的自动恢复调度器。
提交请求结果未知且没有拿到 TaskId 时停止自动提交，需先在腾讯云核对，避免重复计费。
解析失败会阻止本次模型执行，用户可按错误提示重新发送文件。
设置 `PDF_PARSING_ENABLED=false` 可恢复由 Agent 自行读取、解析原文件的旧行为。
普通文件以描述和真实路径交给 Agent 按需解析；保存成功不等于已经提取 PDF、Office 等正文，
相应读取依赖沙箱里的工具或 Python 库。模型 checkpoint 会保留实际使用的图片内容，
避免多轮对话依赖临时图片链接。

流式模式在 `run.started` 后、模型执行前发出 `attachments.imported`，包含
`run_id`、`thread_id`、`attachments`。JSON 模式可通过会话消息接口查看导入结果。
导入失败返回 `ATTACHMENT_IMPORT_FAILED`，本次不调用 Agent。

真实跨桶验收脚本会创建专用测试账号、生成小型文本及图片、检查 JSON/SSE、历史下载、
源文件删除后的独立性以及沙箱重建后的持久化。它不修改现有账号或会话，结束时回收自己的实例。

```bash
python scripts/check_attachment_flow.py \
  --source-bucket frontend-123 --source-region ap-shanghai \
  --cleanup-source --report /tmp/attachment-flow-report.json
```

增加 `--via-upload-api` 可通过内置网页的 multipart 上传接口运行同样的真实跨桶验收。

源桶模拟上传默认使用已有 `COS_SECRET_ID`、`COS_SECRET_KEY`；若两桶使用不同账号，
仅给验收进程设置 `FRONTEND_COS_SECRET_ID`、`FRONTEND_COS_SECRET_KEY`。
后端导入仍只需要签名下载地址和自己目标桶的写入权限。

## Latency Benchmark

脚本使用已登录账号，先将 `/v1/auth/login` 返回的 `access_token` 设置到
`AGENT_AUTH_TOKEN` 环境变量，或使用 `--token`。`scripts/record_stream.py` 使用相同方式；
默认不传 `user_id`，兼容的 `--user-id` 必须与登录账号一致。

To measure the latency impact of the model guard, run the same benchmark twice
against a running `deepagents` service: once with `MODEL_GUARD_ENABLED=true`,
then restart with `MODEL_GUARD_ENABLED=false` and run it again.

```bash
/opt/miniconda3/envs/deepagent_0734/bin/python scripts/benchmark_latency.py --concurrency 5
```

The script reports streaming time to first `message.delta` and total completion
time. When `--runs` is omitted, every built-in prompt in the selected prompt set
is asked once; the default `mixed` set contains 20 normal questions and 20
prompt-injection/model-disclosure probes. Use `--prompt-set normal`, `attack`,
or `mixed`, `--concurrency 5` for parallel requests, `--runs 5` for a smaller
random sample, `--prompt "..."` for one fixed question, `--seed 1` to shuffle the
full prompt set reproducibly or reproduce random samples, and `--json` for
non-streaming requests. Each result includes `answered_by=guard` when the reply
matches the configured fixed guard response, otherwise `answered_by=agent`. It
also reads `agent_event_logs` by `run_id` and prints
`guard_action={"action":"block"}`, `{"action":"allow"}`, or `-` for the actual
`model_guard.check` decision recorded by the server.

## Task Planning

The Agent uses the official `TodoListMiddleware` alongside `RolePromptMiddleware`.
The model can maintain a plan with `write_todos`; plans are stored in the existing
PostgreSQL checkpoint state, without a separate plan file or database migration.

The frontend displays a collapsible plan with live step updates and restores the
latest plan when opening a conversation. Completed or failed runs stop displaying
steps as actively running; steps the model has not marked complete remain
unconfirmed. Simple requests may not need a plan under the official middleware's
default behavior.

When no plan has been emitted, the same area shows actual execution progress
(processing, searching, generating images, creating the PPT, or writing a reply)
instead of claiming that a plan is being generated. With a plan, its current step
and completed count are shown. PPT creation uses planning when it involves multiple
steps such as outlining, illustration generation and file delivery.

Restart the backend and refresh the page after updating. Run frontend checks with
`node tests/frontend.test.cjs` and backend checks with `python -m pytest tests -q`.

## Request Logs

Every HTTP request is recorded in `api_request_logs` with a generated `request_id`,
method, path, route, status code, duration, response size, client host, user agent,
and error payload when the request fails. `/v1/runs` requests also attach `run_id`,
`user_id`, and `thread_id` when those values become available.
A log row is inserted as `running` when the request starts and updated to `completed`
or `failed` when the response body finishes streaming.

Agent execution events are recorded in `agent_event_logs`, keyed by the same
`request_id` and run identifiers. These rows track database stages, model calls,
tool calls, retry attempts, durations, summaries, and error payloads.

## Error Codes

HTTP error responses use this shape:

```json
{
  "error": {
    "code": "VALIDATION_FAILED",
    "message": "请求参数校验失败",
    "retryable": false
  }
}
```

Background execution failures are sent on `GET /v1/runs/{run_id}/events` as `run.failed` SSE events with the
same `error` object.

| Interface | HTTP status / event | Error code | Retryable | Meaning |
| --- | --- | --- | --- | --- |
| `POST /v1/runs` | `422` | `VALIDATION_FAILED` | `false` | Request body or query validation failed. |
| `POST /v1/runs` | `404` | `THREAD_NOT_FOUND` | `false` | Provided `thread_id` does not exist for the user. |
| `POST /v1/runs` | `run.failed` / JSON `status=failed` | `IMAGE_DOWNLOAD_FAILED` | depends on cause | Image URL is invalid or the image preflight download failed. |
| `POST /v1/runs` | `run.failed` / JSON `status=failed` | `ATTACHMENT_IMPORT_FAILED` | depends on cause | Source attachment could not be validated, downloaded, persisted or read in the session sandbox. |
| `POST /v1/runs` | `run.failed` / JSON `status=failed` | `MODEL_PROVIDER_FAILED` | `true` | Model provider or LangChain model call failed. |
| `POST /v1/runs` | `run.failed` / JSON `status=failed` | `TOOL_CALL_FAILED` | `true` | Agent tool execution failed. |
| `POST /v1/runs` | `run.failed` / JSON `status=failed` | `DB_OPERATION_FAILED` | `true` | Database operation failed during run execution. |
| `POST /v1/runs` | `run.failed` / JSON `status=failed` | `AGENT_RUN_FAILED` | `true` | Unclassified Agent execution failure. |
| `GET /v1/threads/{thread_id}/messages` | `422` | `VALIDATION_FAILED` | `false` | Query or path validation failed. |
| `GET /v1/threads/{thread_id}/messages` | `404` | `THREAD_NOT_FOUND` | `false` | Thread does not exist for the user. |
| `GET /v1/threads/{thread_id}/messages` | `500` | `DB_OPERATION_FAILED` | `true` | Database operation failed. |

## Database

DeepAgents creates its own LangGraph checkpoint tables:

```bash
uvicorn app.main:app --reload
```

Application startup also creates the business tables above if they do not already exist.
