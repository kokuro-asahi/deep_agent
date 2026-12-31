# Deep Agents Interface Backend

Phase-one backend for the Agent interface described in the attached API and technical documents.

## Scope

- `POST /v1/runs` for text/image/file conversations. With `stream=true` (default),
  returns HTTP `202` and `{run_id, user_id, thread_id, status: "running"}`;
  execution continues independently of the browser. `stream=false` retains the synchronous JSON response.
  - `GET /v1/runs/{run_id}/events` subscribes to persisted SSE output. Each event has an `id`;
    reconnect with `?after=<id>` or `Last-Event-ID` to replay only later events.
  - `GET /v1/runs/{run_id}` returns durable status and the final result. Both GET endpoints take a required `user_id` query parameter matching the run.
  - `POST /v1/runs/{run_id}/cancel?user_id=...` stops this run and its queued/running subagents. Returns HTTP `200` with `{run_id, user_id, thread_id, status}`; repeat requests are safe. Unknown runs or a mismatched `user_id` return `404`.
    The integration API does not require login, cookies, or bearer tokens.
  - When `thread_id` is empty, provide either `agent_role` or `agent_prompt`.
  - `agent_role` must be one of `general_assistant`, `enterprise_policy_advisor`, `子健diy`, `director`, `cinematographer`, `art_director`, `screenwriter`, or `storyboard_artist`, or `null`.
  - The frontend starts with `general_assistant` (通用助手), also the default for a new chat. Skills remain opt-in; existing chats retain their saved role and skills.
  - When `agent_role` is `null`, `agent_prompt` is used as the Agent system prompt.
  - When `thread_id` is provided, it must already exist; unknown threads return `404`.
  - Role system prompts are loaded from `app/prompts/roles/*.md`.
- `GET /v1/threads/{thread_id}/messages` for reverse chronological Q&A pagination.
  已结束的每轮问答包含按执行顺序排列的 `events`，元素为 `{event, data}`，与 SSE 同名事件格式一致。
  回放时按顺序处理 `message.delta`（相邻文本已合并）、`tool.call.started/completed/failed`、
  `artifact.created` 和 `run.failed`。同一轮内用 `tool_call_id` 合并调用与回调。
  有事件时不要重复追加 `assistant` 或 `tool_messages`。旧记录的 `events` 为空时使用原有字段，
  运行中的轮次通过事件订阅恢复。
  每轮问答的 `tool_messages` 按执行顺序返回工具调用与回调；每项包含 `role`
  （`tool_call` 或 `tool_callback`）、`content` 和 `created_at`。
  `content` 中的调用记录包含 `tool_call_id`、`tool_name`、`arguments`，回调记录包含
  `tool_call_id`、`tool_name`、`status`、`result`（失败时可包含 `error`）。
  无工具记录时返回空数组；分页数量仍按问答轮次计算。内置网页历史接口同样返回这些字段。
- `DELETE /v1/threads/{thread_id}?user_id=...` permanently deletes an idle conversation and its stored context.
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
执行时，输入框右侧显示“停止本轮任务”。点击后，当前轮次进入 `cancelling`，取消本轮排队
子任务并通知主 Agent 和执行中的子 Agent 停止；其他会话和其他轮次不受影响。取消标记保存
在 PostgreSQL 中，请求可以由另一后端进程处理。页面显示“正在停止”，待主任务、子任务
清理完成并释放会话执行锁后，收到 `run.cancelled` 并显示“已停止”（`cancelled`），恢复发送。
已结束的任务再次请求取消会返回原终态，不改写完成或失败结果；完成与取消以数据库先接受
的状态变更为准。`stream=false` 的同步调用也可由另一个请求通过该接口停止，并返回
`status=cancelled`。内置网页对应接口为 `POST /_ui/v1/runs/{run_id}/cancel`，使用当前登录用户。

停止会保留已输出的文字、工具记录、生成文件和已完成子任务，刷新后仍可查看；本轮未返回
结果的工具显示“结果未确认”。模型和工具调用在执行边界检查停止标记，同步调用须等待
当前调用退出后才能完成清理，因此停止可能需要一段时间。已提交的外部视频生成等任务
不会自动取消，已发生的外部操作不回滚。停止期间刷新会恢复 `active_run_id` 和订阅；
订阅也可能通过 `run.snapshot` 返回 `cancelled` 终态。若服务进程在清理完成前退出，重启后
仍按执行中断处理，不自动重放外部操作。

重新打开正在执行的会话时，消息接口返回 `active_run_id`；网页加载历史消息后从头回放该轮
已保存的进度，并继续订阅后续事件。网络中断时自动按最后的事件编号重连，不重新提交任务；
连续重连失败时保留运行状态并提供“重新连接”。后台任务继续持有原有的会话执行锁和沙箱保活，
同一会话同时提交另一轮仍返回 `409 SESSION_BUSY`。

执行由当前后端进程托管，进度存入 PostgreSQL 的 `agent_run_events`。服务停止或进程崩溃
仍会中断未完成任务；启动时仅把没有执行锁持有者的旧运行标记为失败，不自动重放外部操作。
若最后的 SSE 事件尚未保存或是旧任务，订阅可返回 `run.snapshot` 终态，客户端按状态和消息历史恢复结果。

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

### PostgreSQL 并发配置

`start.sh` 和 Docker 默认启动 4 个 Uvicorn 进程。可通过启动环境变量
`WEB_CONCURRENCY` 调整，例如 `WEB_CONCURRENCY=2 bash start.sh`。开发模式 `--reload` 使用单进程。

| 每个进程的配置 | 默认值 | 用途 |
| --- | --- | --- |
| `PG_POOL_MIN` / `PG_POOL_MAX` | 8 / 64 | 业务表和任务队列 |
| `CHECKPOINT_POOL_MIN` / `CHECKPOINT_POOL_MAX` | 4 / 32 | LangGraph 检查点 |
| `CHECKPOINT_SAVERS` | 16 | 按存储线程 ID 稳定分配的 Saver 实例，共享检查点连接池 |

默认四进程的两个连接池合计最少 48、最多 384 个连接。每个活动主任务还会独占一个
RunGuard 连接，估算数据库容量时还需预留启动、管理及其他服务的连接。连接池大小不代表任务吞吐量。
同一部署的各进程应使用相同的 `SUBAGENT_CONCURRENCY`。变更调度锁版本时先排空运行中任务，
再统一重启所有进程，避免旧版调度器与新版同时领取任务。

## 本地 Agent 诊断台

在项目根目录运行 `python scripts/run_inspector`，打开 [本地诊断台](http://127.0.0.1:8096/)。在 `scripts/run_inspector/` 下按需配置 `.env.dev`、`.env.test` 和 `.env.prod`，即可在页面右上角切换 PostgreSQL 环境，只读查看运行时间线、子任务并发、重复命令、性能和重试。详见[数据库环境配置](scripts/run_inspector/README.md#数据库环境配置)。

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

### 桌面短剧工作台

从左侧「短剧创作」进入，填写故事创意或上传剧本，选择画幅、风格、目标时长和声音方案。
新项目固定使用导演角色和 `short-drama-production` 技能，默认仅制作文字分镜。
选择「分镜图」或「整集视频」会向导演助手明确请求对应媒体制作，可能消耗生成额度。
会话列表通过 `active_skill_ids` 识别已有短剧，更新后需要重启后端，无需数据库迁移。

分镜工作台需要启用 DeepAgents 和沙箱工作区。它通过当前会话的文件接口读取
`/workspace/short-drama/<项目名>/production.json`，支持切换项目目录，字段见
[短剧制作技能](skills/short-drama-production/SKILL.md)。单个记录应控制在文本预览上限 256 KB 以内。
缺失或格式不兼容的旧记录可通过「起草整理请求」让导演助手补齐。
「剧本」「角色与场景」「分镜表」分别预览已保存的 script.md、bible.md、shots.md。

执行期间每 8 秒读取制作记录，结束时再刷新一次。片段进度以已保存的采用版本为准，
与对话任务是否结束分开显示。「刷新分镜」仅读取文件，如需查询外部视频任务，点击
「起草进度查询」并在导演对话中发送。单镜讨论、后续分镜图与视频请求同样先生成草稿。

### 对话和文件

对话正文与执行详情分别展示。顶部摘要条显示当前步骤和完成数量，右侧执行栏按
“执行计划 / 子 Agent / 工具记录”分类，并可随时收起。桌面执行栏支持拖动左侧
分隔线调宽，双击恢复默认宽度，浏览器会记住宽度偏好。收起后右侧保留拖柄，向左
拖动即可展开；电脑窄窗口也可调宽，无需打开工作区文件。子任务卡片默认折叠，展开后
查看指令、进度、结果和附件；连续工具调用在正文中合并为记录入口。窄屏默认收起
执行详情，点击摘要或工具记录后以抽屉打开，支持按 Escape 关闭。状态同步失败时
保留已有子任务并自动重试，也可手动刷新。

右上角“工作区”的文件栏也可独立拖动左侧边界调宽，并记住自己的宽度。收起后可从
右上角边缘拖柄拉开，双击复位。点击文件可直接预览 Markdown、文本/代码、图片、MP4 和
PDF、DOCX、XLSX 和 XLS；Markdown 可切换阅读和源码视图。DOCX 在浏览器内转换，保留标题、列表、表格及常见内嵌图片，
分页及复杂排版请下载原文件查看。Excel 在浏览器中按需解析，可切换工作表，不重算公式。最多预览前 30 张工作表，每表前 200 行、50 列，长文本可能截断。DOC、PPT 等其他格式提供下载；目录中已有同名
PDF 时可打开该 PDF。文本仅读取前 256 KB，图片、PDF、Excel 和 DOCX 预览上限为 50 MB，DOCX 和 XLSX 展开后上限为 100 MB。
`GET /v1/threads/{thread_id}/files/preview?user_id=...&path=...` 返回预览信息，
`GET /v1/threads/{thread_id}/files/content?user_id=...&path=...` 读取图片/PDF/DOCX/Excel，MP4 返回私有 COS 内联播放签名，支持浏览器 Range 播放；增加 `download=true`
可下载原文件。对外接口按业务 user_id、会话及工作区路径定位数据，直接读取已保存的存储对象，
不会启动沙箱。修改后端后需重启服务（开发模式 `--reload` 会自动加载）。

登录用户打开右上角“工作区”后，可在文件列表下方展开“对话摘要”，查看自己当前会话
所有已保存上下文版本的压缩摘要。支持按版本筛选、展开正文、
刷新和加载更早摘要；摘要按压缩事件去重，不会为继承同一摘要的每条 checkpoint
重复展示。没有触发过压缩的版本显示空状态，对话运行结束后自动刷新展开的摘要区。
`GET /v1/threads/{thread_id}/summaries` 按业务 `user_id` 和会话定位摘要；接口必填 query `user_id`，并接受 `context_version`、`cursor` 和 `limit`（默认 20，最多 100），只读取
主 Agent 的摘要状态，不读取整段消息历史。历史摘要能否查看取决于对应 checkpoint
和摘要 blob 是否仍保留；旧序列化格式无法解码时单独提示该条记录。

主 Agent 和子 Agent 默认在有效输入上下文估算达到 **100,000 token** 时触发摘要，
保留最近 10 条消息（工具调用和返回分别计数，切分时保留完整调用组）。通过 `.env` 的 `AGENT_SUMMARY_TRIGGER_TOKENS` 可修改阈值，
修改后重启后端生效。阈值检查前仍会按框架策略缩减旧工具调用的大参数。

主 Agent 和子 Agent 在默认摘要格式中记录任务阶段、完成依据、文件覆盖范围、产物和下一步。压缩后结合最近消息继续执行，仅按需核实缺口。上述行为由提示词引导。

开发时先启动后端，再运行：

```bash
cd frontend
npm run dev
# 后端使用其他端口时：
VITE_API_PROXY_TARGET=http://127.0.0.1:8000 npm run dev
```

打开 Vite 输出的开发地址（默认 `http://localhost:5173/static/`）。
开发服务器代理 `/_ui`、`/v1` 和 `/health` 到 `http://127.0.0.1:8089`，沿用同源 Cookie 认证。
`VITE_API_PROXY_TARGET` 仅供开发代理使用，生产 API 始终与页面同源。

前端验证：`cd frontend && npm test`。测试覆盖 React 交互、流式消息、Markdown、
PPT 预览、登录失效清理、请求竞态和管理员账户操作。

`AGENT_BACKEND=echo` is the default development mode. Set `AGENT_BACKEND=deepagents` and provide model credentials to use Deep Agents.

输入框右下角选择「自定义模型…」，填写模型 ID、API 基础地址和真实 API Key，
每次发送均将三个参数一起提交。同一对话可每轮修改，原有上下文会继续保留。
接口须兼容 OpenAI Chat Completions，并支持 Agent 所需的工具调用。
网页 Key 输入框使用密码样式，仅在当前页面内存暂存；刷新页面或退出登录后清除，不写入浏览器本地存储。

`POST /v1/runs` 和 `POST /_ui/v1/runs` 的请求体使用以下三个同级字段：

```json
{
  "model": "qwen3.7-plus",
  "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
  "api_key": "sk-your-real-api-key"
}
```

`model` 是实际传给服务的模型 ID，不要求预先加入后端模型列表；自定义连接的三个字段必须一起传。
`base_url` 为接口基础地址，不加 `/chat/completions`；`api_key` 直接填写调用方的真实 Key，
不填写环境变量名称。无需在后端配置该 Key 或地址绑定，模型请求使用调用方提供的地址和 Key。
本地服务无需鉴权时也需传非空占位值，例如 `"api_key": "EMPTY"`。
参数不完整、Key 为空或地址格式无效时返回 HTTP 422，JSON 与流式运行均支持。
请求不再接受 `api_key_env`；该字段仅用于服务端 `AGENT_MODEL_CONFIGS` 预设配置。
Key 不写入会话、消息或运行元数据；请求对象与运行连接隐藏 Key，模型异常和审计错误中的 Key 会脱敏。
修改本轮参数无需重启；对外调用生产接口时使用 HTTPS 传输。

本轮主 Agent、后台子 Agent、上下文摘要和模型识别检查使用同一模型连接。子任务绑定父运行进程，凭据只在内存中传递。
原有默认配置和 `AGENT_MODELS` / `AGENT_MODEL_CONFIGS` 预设仍可使用：
只传 `model` 时选择后端预设，三个参数都不传时使用默认值。
模型列表接口为 `GET /v1/models`（内置前端使用登录后的 `GET /_ui/v1/models`），
仅返回预设 ID 和显示名称。配置在当前登录期间保留，任务执行期间暂不可修改。

输入框旁的「思考」提供默认、开启、关闭，支持逐轮切换。默认不发送思考参数，
保留服务端原有行为；明确开启或关闭后，按服务选择「参数格式」：

| 参数格式 | 本服务请求字段 | 转发给模型的参数 |
| --- | --- | --- |
| 千问 / enable_thinking | `"enable_thinking": true` 或 `false` | `enable_thinking` 放在 HTTP JSON 顶层 |
| 本地 vLLM / chat_template_kwargs | 同上，另加 `"thinking_parameter": "chat_template_kwargs"` | `chat_template_kwargs.enable_thinking` |

例如，千问自定义连接关闭思考：

```json
{
  "model": "qwen3.7-plus",
  "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
  "api_key": "sk-your-real-api-key",
  "enable_thinking": false
}
```

思考参数可以和默认模型、预设模型或自定义连接一起使用。`enable_thinking` 必须为 JSON
布尔值，不能用字符串 `"false"`。
各服务的扩展参数经 SDK 的 `extra_body` 传入，SDK 会把它们合并到实际 HTTP 请求体。
主 Agent 和后台子 Agent 使用相同的模型、地址、凭据、思考开关和参数格式。未指定时，两者均使用服务默认配置。
切换为「默认」后不会继承上一轮发送的开关；对话上下文仍会保留。

`DASHSCOPE_DIRECT=true` 可让使用服务默认地址的 DashScope 模型直连，仅匹配
`dashscope.aliyuncs.com`。此时模型 HTTP 客户端忽略环境代理和环境证书配置，仍校验 TLS。
请求中传入的自定义连接及其他工具不受影响。该选项默认关闭，修改后需重启服务。

支持 OpenAI 格式并不保证支持所有思考参数或能够关闭思考，部分模型始终思考。
格式和能力说明见 [阿里云百炼](https://help.aliyun.com/zh/model-studio/deep-thinking/) 和
[vLLM](https://docs.vllm.ai/en/latest/serving/online_serving/openai_compatible_server/)。

Set `BOCHA_API_KEY` to enable the `bocha_search` web search tool.
`MODEL_GUARD_ENABLED=true` runs a lightweight model-disclosure guard before the main Agent call. Requests about model identity, internal performance parameters, prompts, or implementation details return `MODEL_GUARD_RESPONSE`; all other requests continue to the original Agent flow.

## 对外接口与内置前端登录

对外 `/v1` 服务无需登录、Cookie 或 Bearer，也不要求先创建本项目账号。
调用方的 `user_id` 是业务数据标识，用来定位会话、运行、文件和子任务：

- `POST /v1/runs` 在 JSON 中必填 `user_id`，新建和续聊都需要。
- 运行状态、事件订阅、历史、工作区、摘要、子任务、`/v1/threads/mine`
  和附件上传在 query 中必填 `user_id`。
- `GET /v1/threads/by-user/{user_id}` 直接使用路径中的 ID。
- 技能、子 Agent 类型、健康检查无需用户参数；已交付文件使用返回的完整链接。
- 同一会话或运行需搭配创建时的业务 `user_id`；不匹配返回 404，表示没有对应数据。

```bash
curl http://127.0.0.1:8089/v1/runs \
  -H 'Content-Type: application/json' \
  -d '{"user_id":"business-user-001","agent_role":"general_assistant","content":[{"type":"text","text":"你好"}]}'
curl -N 'http://127.0.0.1:8089/v1/runs/<run_id>/events?user_id=business-user-001&after=0'
curl 'http://127.0.0.1:8089/v1/threads/by-user/business-user-001'
```

内置网页仍保留登录和账户管理，通过独立 `/_ui/v1` 接口调用：
`/_ui/v1/auth/login`、`/_ui/v1/auth/me`、`/_ui/v1/auth/logout`、
`/_ui/v1/admin/users`，以及对应的工作区业务接口。这些路径不纳入对外 OpenAPI。

左侧每条对话右侧的垃圾桶按钮可删除指定会话，确认后调用删除接口。
删除当前对话后自动回到空白对话；删除其他对话不会打断当前对话。

```http
DELETE /v1/threads/{thread_id}?user_id={business_user_id}
```

对外接口沿用业务 `user_id` 约定，query 中必填；内置网页使用
`DELETE /_ui/v1/threads/{thread_id}`，从登录态取得所属用户，不能指定其他账号。
成功返回 **204 No Content**；不存在或不属于指定用户返回 **404 THREAD_NOT_FOUND**；
主 Agent 执行锁仍被占用，或有待执行、运行中、停止中的子任务时返回 **409 SESSION_BUSY**。
删除不会强制终止任务，可在任务结束后重试。

删除在同一数据库事务内清理会话、消息、运行及其 SSE 事件、子任务、视频任务记录、
沙箱映射，以及全部已知上下文版本的 LangGraph 检查点、blob、pending writes（含历史摘要）。
检查点表尚未创建的 echo 环境也可删除；任一步失败会回滚，其他用户和其他会话的数据保留。
运维审计日志、云端 COS 文件及外部视频服务任务不会被清理或取消；沙箱实例按原 TTL 到期。

验证：`cd frontend && npm test`；后端接口与权限测试为
`python -m pytest tests/test_thread_deletion.py tests/test_auth.py`。
真实 PostgreSQL 清理、隔离、运行锁与回滚验证：
`python -m pytest tests/test_thread_deletion_postgres.py --thread-postgres`，仅操作随机临时 schema。
内置网页的业务身份仍由登录会话绑定，保留账号停用、密码重置、管理员权限及跨用户检查。

内置账号首次启动时初始化管理员，默认账号密码均为 `admin`；
`AUTH_ADMIN_USERNAME`、`AUTH_ADMIN_PASSWORD` 仅用于首次初始化。
`AUTH_SESSION_TTL_SECONDS` 默认 86400 秒，HTTPS 部署设置 `AUTH_COOKIE_SECURE=true`。
内置网页使用 HttpOnly、SameSite=Lax Cookie，重置密码或停用账号撤销其登录会话。
这些账号设置不控制对外业务 API 或外部用户的子任务执行。

跨域浏览器调用通过 `CORS_ALLOWED_ORIGINS` 配置允许的页面来源；
`PUBLIC_BASE_URL` 设置为实际对外地址。修改后需要重启后端并部署重新构建的前端。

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
图片顺序与提示词中的图1、图2对应。会话文件只从当前运行绑定的沙箱读取，并拒绝符号链接；
子任务不直接读取主会话图片，参考图编辑由主 Agent 完成。生成结果返回的 `/workspace` 路径和
当前会话的文件链接均可作为参考图。
不会向生图服务传递 COS 凭据或前端接口链接。

沙箱启用时，新图片直接保存到会话挂载的私有 COS，路径为
`/workspace/generated/images/<img_id>/generated-<n>.png`（扩展名按实际结果），
子任务图片保存于自身 `/workspace/subtasks/<task_id>/generated/images/`。
工具返回 `path`、文件下载 `url` 和内联 `preview_url`，聊天卡片和工作区文件列表均可查看。
上传后验证沙箱实际可读；遇到挂载负缓存时通过同一挂载修复。后续视频、剪辑和 PPT 优先使用 `path`。
预览和下载链接保存在历史消息中，访问时检查文件描述和会话记录，再生成短期 COS 签名，刷新页面不会丢失文件。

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

## MiniMax-H3 视频生成

开启 `VIDEO_GENERATION_ENABLED=true` 并重启后端后，主 Agent 可使用 MiniMax-H3 Ref2VA 服务，无需选择 skill：

| 工具 | 用途 |
| --- | --- |
| `submit_image_video(image, prompt, parameters, request_key)` | 参考图片生成带声音的视频，默认 5 秒、24 FPS、短边 768、50 步；多路模式使用唯一镜头尝试标识 |
| `submit_audio_video(image, audio, prompt, parameters)` | 参考图片和已有音频生成音视频，不保证精确口型同步或逐字复现 |
| `get_video_status(task_id, wait_seconds=60)` | 按原任务等待；不传 task_id 列出当前会话最近任务 |
| `download_video(task_id)` | 下载已完成的 MP4、上传 COS，并在消息中展示播放器和下载链接 |

保留既有 `WAN_*` 环境变量名，两个服务地址均默认使用 `http://10.1.80.12:9216`，
即 `WAN_I2V_BASE_URL` 和 `WAN_S2V_BASE_URL`。地址不带 `/v1`，服务无需 API Key。
HTTP 请求绕过环境代理。素材来自当前主会话，需启用 `SANDBOX_ENABLED`；图片支持
附件或 `generate_image` 返回的 `/workspace/...` 路径及当前会话的文件链接，沿用当前图片输入的
10 MiB、2000 万像素限制。音频只接受当前会话的 WAV、MP3、M4A、FLAC、OGG 文件，
大小受附件上传限制和工具的 64 MiB 上限共同约束。素材通过 `conditions` 的 data URI
直接随 `/v1/videos` 请求传递，不再调用 `/v1/files`，不暴露 COS 凭证或公共素材链接。

`parameters` 可设置 `seconds`（4–15 整数秒，默认 5）、`short_edge`（固定 768）、
`aspect_ratio`（16:9、9:16、1:1、4:3、3:4）、`steps`（2–80，默认 50）、`seed`、
`shift`（默认 12）和 `audio_flow_shift`（默认 3）。
不支持旧 Wan 的 `size`、`frame_num`、`guidance_scale`、`negative_prompt`、`num_clip`；帧率为 24 FPS，
服务会对齐实际帧数，时长与宽高以生成文件为准。参考图片不保证作为首帧；
当前模型不支持纯文生视频和首尾帧约束，音频参考不自动决定输出时长。

可直接上传图片后说“让这张图动起来，镜头缓慢推进，请生成视频”；
同时上传人物图和音频后说“参考这张人物图和这段音频生成视频”。
只有文字素材时，Agent 可先调用生图工具取得参考图，再提交图生视频。

任务保留 `wan_...` 本地标识；服务根地址、远端 UUID、状态和交付结果持久保存于
`agent_video_jobs`，查询和下载使用当前业务用户、当前会话的任务。
I2V 默认每会话两个在途任务，对应 `WAN_I2V_CONCURRENCY=2` 和当前服务的双 worker；
多个独立服务可用逗号分隔的 `WAN_I2V_BASE_URLS`，每地址一个槽位，最多四路。
多路模式每个镜头尝试必须传入唯一 `request_key`（如 `EP01-S001-v1`）；相同标识
重放复用原任务，包括已完成和提交结果不确定的任务。素材或参数变更使用新版本标识。
槽位满返回 `capacity_full`，不创建新任务；查询原任务释放槽位后继续提交待办镜头。
S2V 保留单任务逻辑。查询不传 ID 时同时返回实际 I2V 并发上限。
原生 `in_progress` 状态映射为持久化的 `processing`，失败原因从 `error.message` 提取。
使用相同 `request_key` 会复用已失败的尝试；修复输入或接口后重新生成请使用新版本标识。
生成期间每 10 秒查询一次，每次工具最多等待 60 秒；达到工具预算后可在同一会话继续询问。
关闭页面不会取消模型端任务；任务不会自动取消，也不会自动推送完成结果，需由 Agent 查询并交付。

POST 超时、5xx 或成功响应无法解析时，记录为 `unknown`，禁止自动重提。
维护方需在原服务核对任务，并为记录恢复 `video_id` 和真实状态；如果确认未创建任务，
才可将记录标记为 `failed` 后重新提交。查询和下载失败时保留原任务，只重试 GET。
MP4 下载上限由 `VIDEO_MAX_DOWNLOAD_BYTES` 控制（默认 512 MiB），新结果直接保存到
当前会话沙箱挂载的私有 COS，路径为 `/workspace/generated/videos/<wan_id>.mp4`。
不再使用公共视频前缀或生图的公开 ACL；`VIDEO_UPLOAD_PREFIX` 为旧配置，现已不用于新视频。
聊天卡片和工作区文件预览均支持播放视频。访问时核对文件描述，短期签名自动按访问重新签发。
生成完成后调用下载工具才会交付，内网 URL 不作为用户下载地址。

验证：`python -m pytest -q tests/test_video_generation.py`；
持久化、并发与隔离验证：`python -m pytest -q tests/test_video_jobs_postgres.py --video-postgres`，
后者仅使用临时独立 schema，结束后清理。

「短剧制作（I2V）」技能另提供 `review_storyboard_images`，将锁定人设、场景要求和
真实候选图交给默认多模态 LLM 独立审核，不需要额外模型配置。候选图未通过时先调用
现有参考图编辑接口修图并复审，通过后才用于该技能的 I2V 制作。

完整真实链路验收（会实际提交一次 2 步短视频推理）：

```bash
python scripts/check_video_flow.py --kind i2v --output-dir /tmp/wan-agent-i2v
python scripts/check_video_flow.py --kind s2v --audio /path/to/speech.wav --output-dir /tmp/wan-agent-s2v
```

脚本验证真实 Agent 的工具选择、附件导入、单次提交、持久化和 COS MP4 下载，
结束后删除自己的源上传、回收自己的沙箱并停用诊断账号，保留视频和验收报告。

## PPT 生成

启用 `AGENT_BACKEND=deepagents` 和沙箱后，新建会话选择 `ppt-generation` 技能。
主 Agent 在沙箱执行 `skills/ppt-generation/scripts/render.py`，再通过
`publish_sandbox_files` 发布 PPTX 和可用的 PDF 预览。

支持 16:9 版式、四种主题、文字要点、图片和演讲者备注，每份 1–50 页。
流式和同步回复均不在正文末尾追加下载链接。使用结构化附件展示下载入口，历史会话从助手消息的文件内容块恢复附件。

前端按 `artifact.created` / `artifacts` 展示文件，直接使用 `metadata.url` 下载、
`metadata.preview_url` 预览。`preview_status` 为 `ready` 时可预览；转换失败仍保留 PPTX。
公开接口返回持久路径 `/v1/artifacts/sandbox/{token}/{file_name}`，跨域时按 API 服务地址解析。
下载时跟随 307 跳转，保存原始路径即可，无需刷新。PDF 预览直接返回文件内容。
直接交付的 PDF（不超过 50 MiB）也会自动返回 PDF 预览信息，并可在对话文件卡片中展开。
历史 PDF 交付链接可追加 `?preview=true` 获取内嵌 PDF 响应；原下载链接保持下载行为。
配置见 [技能环境说明](skills/ppt-generation/references/environment.md)。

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
子任务工具预算默认继承 `MAX_TOOL_CALLS`，可用 `SUBAGENT_MAX_TOOL_CALLS` 单独设置，0 表示不限额。
工具指令泄漏到正文、参数 JSON 无效或工具名缺失时，整批工具暂停执行，要求模型重新提交。
`MAX_CONSECUTIVE_FORMAT_ERRORS`（默认 3）限制连续纠正次数，格式正常后清零。
`MAX_TOTAL_FORMAT_ERRORS`（默认 10）限制单次 Agent 执行的累计纠正次数，主任务与各子任务独立计数。任一值为 0 时不纠正。
模型请求尚未输出任何片段时，临时网络或服务异常最多重试 3 次，默认等待 2、4、8 秒。有效的 Retry-After 优先，超过 60 秒则停止重试。
预算在工具执行前检查，每轮提示剩余额度；用尽后关闭工具并保留纯文本交接机会。
每次工具请求和结果记录到 `agent_event_logs` 的 `subagent.tool.call` 事件，可按 `task_id` 排查重复操作或失败重试。

在“执行详情 → 子 Agent”展开任务可查看运行监控。任务列表接口的可选 `monitor` 字段保存最新快照，
包括执行阶段、请求次数、模型请求起止时间、首个和最近输出片段时间、片段数、待返回工具和调用预算。
时间戳以 Unix 毫秒计。运行时按变化每秒最多写入一次，结束时随状态保存最后快照。监控不保存模型正文或工具参数。
启动时自动为 `agent_subtasks` 增加 `monitor` 列。旧任务只有原有统计，无法回填历史片段。

模型请求期间，连续 30 秒没有可见输出片段会显示提示，不影响执行超时或重试策略。
进程心跳反映工作进程的租约是否有效，无法单独证明模型正在生成。流式片段可能包含工具参数增量，
片段数与 token 数没有固定对应关系。已结算输出采用已完成消息上报的用量，上次请求均速按上次完成请求的输出 token 数除以请求总耗时计算（含等待首个片段的时间）。
重试次数仅统计框架回调报告的重试，底层 SDK 内部重试可能不可见。

详细设计、官方依据和运行边界见 [子 agent 设计](docs/architecture/subagents.md)。

```dotenv
SUBAGENTS_ENABLED=true
SUBAGENT_CONCURRENCY=4
# 每个 Run 的沙箱操作并发上限（1～32），同一子任务目录读写互斥，Shell 独占
SANDBOX_MAX_CONCURRENCY=8
SUBAGENT_TIMEOUT_SECONDS=600
```

每个 user_id 独享并发额度，跨线程、跨进程共享。运行中和取消中的任务占用额度，排队数量不限。
主任务和子任务按 `run_id` 汇总用量。启动时自动为 `agent_runs` 增加 `budget_tools`、`budget_tokens` 两列。整轮执行时间默认 3600 秒，由 `RUN_MAX_DURATION_SECONDS` 控制，非正数关闭时间限制。整轮工具调用总数和模型上报的 token 用量仅用于统计。派发 task 计入主任务额度，子任务内部的工具调用计入各自额度。时间在调用边界检查，在途请求和最后的文字交接可能超过阈值。

主任务工具额度或整轮时间剩余 15% 时进入收尾（`RUN_FINALIZE_RESERVE_RATIO`），仅保留读取、保存、合并和发布等工具。连续相同调用返回相同结果默认 3 次提醒、5 次停止，连续相同错误 3 次停止，视频状态与子任务列表轮询除外。重复时已有文件可再用最多 5 次工具收尾。耗尽后仅允许文字交接。相同文件任务复用本轮已有结果，结构化文件任务以子角色、输出 ID 和路径识别单元，初次派发后默认可返工 2 轮（`TASK_MAX_REVISION_ROUNDS`）。
排队任务在重启后继续调度；执行中任务若进程退出或失去租约会标记失败，不自动重放，
以免重复产生外部操作。主 agent 自动等待本次分派的任务结束并读取结果，再继续生成回答。
等待期间 SSE 每 15 秒发送心跳，页面持续更新子任务进度。
网络断开或父运行失败后，已提交的子任务仍可继续；重新进入会话查看任务，
后续对话可让主 agent 查询已有结果，不会自动重放失败的父运行。

子任务不依赖本项目账号表；执行超时或会话失效会终止任务。
自动停止不回滚已生成文件或已发生的外部操作。

对外子任务 API 无需登录，传 query `user_id`；后端按业务用户、会话和上下文读取记录。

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

Only `*/SKILL.md` directly below a configured directory is exposed in the skill
picker. Nested skill files belong to their enclosing package. Optional
`metadata.display_name` supplies a picker label without changing the skill ID.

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

内置网页支持从输入框工具区选择附件、拖入文件或图片，以及粘贴截图。
添加后先显示待发送附件和上传状态，上传失败可重试或移除，全部上传成功后可单独发送附件或附加文字。
单条消息最多八个附件，普通文件最多 50 MiB，PNG/JPEG/WebP 图片最多 10 MiB。
切换对话、退出登录会清理待发送附件；发送后文件卡片会更新为本会话自己的访问地址。

内置网页通过`POST /v1/attachments?user_id=...` 接收 `multipart/form-data` 的 `file` 字段，
后端使用配置的 `COS_BUCKET` 作为上传暂存桶，返回 `type`、`url`、`file_name`、`mime_type`、
`size_bytes`、`source_file_id` 和 `expires_at`；网页将附件信息随消息提交到 `/v1/runs`。
源下载链接有效期一小时，过期时可点击重试重新上传。上传不依赖 `thread_id`，浏览器不接触 COS 密钥。
暂存对象位于私有的 `frontend-uploads/` 前缀，可按部署需要配置该前缀的生命周期清理规则。

前端先将文件上传到自己的私有 COS 桶，再在 `/v1/runs` 的 `content` 中提交
`file` 或 `image` 内容块。后端先创建或获取所传业务 user_id 的会话，然后把附件导入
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

`file.url` 使用有效的 HTTPS GET 签名链接，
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

会话历史仅保存我们自己的文件路径和携带业务 user_id 的稳定访问链接，不保存源签名或图片 Base64。
图片原件留在沙箱，同时以内联图片内容交给模型，视觉能力取决于配置模型。

### Word / PDF / Excel 程序预解析

默认启用 `DOCUMENT_PARSING_ENABLED=true`。发送 Word、PDF 或 Excel 附件后，后台 Run 会先导入附件，
再由后端强制运行沙箱解析程序，完成并保存结果后才调用模型。
这一步不是由模型选择的工具调用，不会让模型自行判断文件格式、编写解析代码或重试解析。
模型仍可使用读取、搜索工具按需查看已提取的正文，这与程序解析是不同阶段。

- **文字型 PDF**：沙箱中的 `app/sandbox/pdf_text.py` 用 `pypdf` 提取文字层，保留从 1 开始的物理页码。
  扫描图片、插图及图表视觉内容不识别，表格和复杂排版不保证还原。
  全篇没有可提取文字、加密或损坏时明确报错；部分页缺少文字时标记缺失，空白页也会标记。
- **Word `.docx`**：沙箱中的 `app/sandbox/word_text.py` 直接读取 OOXML，使用 Python 标准库，
  按文档顺序提取正文段落和表格，并附加页眉页脚、脚注和尾注文字，不运行 Office 或加载外部关系。
  不识别图片、不还原完整排版。Word 页码依赖排版引擎，输出按内容块编号，不提供可靠页码。
- **旧版 Word `.doc`**：先在沙箱的独立 LibreOffice 配置目录中转换为 DOCX，然后使用同一提取流程。
  镜像需要安装 `libreoffice-writer`，只有 Impress 的镜像不保证支持 DOC；缺少组件或转换失败时明确报错，
  不回退到模型自行解析。DOCX 不需要 LibreOffice，也不会先转成 PDF。
- **Excel `.xlsx` / `.xls`** 使用 `app/sandbox/excel_text.py` 提取全部工作表（包括隐藏表和隐藏行列）。
  Markdown 按表分节，每行记录非空单元格坐标和值。`structure.json` 中的 `sheets` 按工作表顺序保存
  `name`、`state` 和 `cells`，例如 `{"A1":"金额","C3":0}`。不保留显示格式，不执行宏或重算公式。
  XLSX 保留普通公式文本，XLS 读取已保存的值，可能过期或缺失。每个工作簿最多 50 万个非空单元格。
  部署前请在沙箱镜像中运行 `python3 -m pip install -r sandbox/requirements.txt`，更新模板后使用新沙箱。
  本地运行 Excel 测试还需要 `xlwt` 生成旧版样例。

沙箱依赖清单见 `sandbox/requirements.txt`。PDF 需要预装 `pypdf`，运行时不自动联网安装。
`DOCUMENT_PARSING_TIMEOUT_SECONDS` 默认 120 秒，`DOCUMENT_PARSING_OFFICE_COMMAND` 默认 `libreoffice`。
旧配置 `PDF_PARSING_ENABLED` / `PDF_PARSING_TIMEOUT_SECONDS` 保留为未配置新变量时的默认值；
新变量同时控制 Word、PDF 和 Excel。宿主服务器不加载文档解析库，不执行文字识别，也不调用外部文档解析服务。
当前文字提取上限为 32 MiB，PDF 最多 5000 页；DOCX 解压大小、XML 大小和条目数也有限制。
Python 解析进程地址空间限制为 1 GiB；LibreOffice 子进程使用沙箱自身资源限制。

上传接口仍立即返回；发送消息后开始程序预解析。前端继续监听 `attachments.parsing`、
`attachments.parsed`、`attachments.parse_failed` 事件，处理状态也保存在附件 `parsed_document` 字段中。
解析失败会阻止本次模型执行，用户可根据错误提示重新上传；同一会话、相同内容和解析器版本可以复用校验过的结果。
结果丢失或被修改时重新提取。关闭预解析开关会恢复由 Agent 按需自行读取原文件的行为。

正文位于 `/workspace/parsed/<sha256>/<parser-version>/result/document.md`。
PDF 的 `pages.json` 保存逐页文字和页码，Word 的 `structure.json` 保存段落、表格与内容块编号。
模型只收到结果路径和元信息，不会将全文自动塞入上下文，也不自动建立向量索引。
结果经沙箱同步和私有 COS 校验后才标记完成；PDF 缓存元数据位于 `pdf-text-cache/`，
Word 和 Excel 缓存元数据位于 `document-text-cache/`，均按用户、会话、文件哈希和解析器版本隔离。
原始文件保留用于核对和下载。

实际联调：

```bash
python scripts/check_pdf_flow.py --report /tmp/pdf-flow-report.json
python scripts/check_pdf_flow.py --format docx --report /tmp/word-flow-report.json
```

脚本生成小型文档，验证上传、强制沙箱解析、模型读取正文和 JSON/SSE 缓存复用。
使用独立临时 PostgreSQL schema 和短期沙箱，退出时清理测试数据库、上传暂存文件和实例；
COS 会话测试副本和结果保留供核对，会产生模型、沙箱与存储费用。报告不包含凭证、令牌或签名链接。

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

`scripts/benchmark_latency.py` 和 `scripts/record_stream.py` 直接调用对外接口，
必填 `--user-id`，无需登录或令牌。云服务真实链路验收脚本继续通过独立 `/_ui/v1`
路径验证内置网页的登录流程。

To measure the latency impact of the model guard, run the same benchmark twice
against a running `deepagents` service: once with `MODEL_GUARD_ENABLED=true`,
then restart with `MODEL_GUARD_ENABLED=false` and run it again.

```bash
/opt/miniconda3/envs/deepagent_0734/bin/python scripts/benchmark_latency.py --user-id benchmark-demo --concurrency 5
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

### 按运行查看耗时

用 `run_id` 关联整轮记录。后端计时事件把毫秒耗时写入 `agent_event_logs.duration_ms`，把 UTC 开始和结束时间写入
`input_summary.started_at` 和 `input_summary.ended_at`。
当 `model.call` 的 `input_summary.timing_source` 为 `http_request` 时，`created_at` 和
`started_at` 都取应用将请求交给 HTTP 传输层前的时间，包含后续等待连接的耗时。
每次请求（包括重试）开始时异步插入一行 `running`，结束时更新同一行的状态、耗时和结束时间。
按 `run_id`、`event_name = 'model.call'` 和 `created_at` 可查请求时间。其他事件的
`created_at` 为写入时间，工具和计划事件在本段执行退出时批量写入。

| 要看的时间 | PostgreSQL 位置与口径 |
| --- | --- |
| 接口受理 | `api_request_logs.duration_ms`，筛选该轮的 `POST /v1/runs` 或 `POST /_ui/v1/runs`。流式提交返回 `202`，同步提交包含整轮执行。 |
| 整轮持久状态 | `agent_runs.created_at`、`completed_at`、`status`。两时间之差从创建运行记录算到写入终态，适合包含失败和取消的统计。 |
| 后台调度与首段正文 | `agent_event_logs` 的 `run.background_wait`、`run.execution`、`run.first_text`。分别计后台任务调度等待、执行时间、流式执行开始到后端产出首段非空正文。 |
| 附件、图片、前置检查、收尾 | `attachments.import`、`attachments.parse`、`images.preflight`、`model_guard.check`、`sandbox.sync`。结果落库沿用 `save_trace_messages`、`save_assistant_message`、`complete_run` 等现有 DB 事件。 |
| 每次模型调用 | `model.call`。在 `input_summary` 读 `model_call_id`、`agent`、子任务的 `task_id`。在 `output_summary` 读 `first_chunk_ms`、`retry_count`、`retry_wait_ms`。首片段指框架可见的正文、思考或工具请求。适配器可能过滤思考帧，无有效流式片段时没有首片段值。重试统计取框架上报的重试。 |
| 每次工具执行 | `tool.execution`。在 `input_summary` 读 `tool_call_id`、`tool_name` 及所属 Agent。父 Agent 的 `task` 工具耗时包含等待该子任务返回的时间，并行工具的耗时会重叠。博查搜索的计划退避时间仍从 `retry` 事件的 `input_summary.next_delay_seconds` 读取。 |
| 视频执行 | 按 `tool_name` 查看提交、状态查询或等待、下载三类工具耗时。拿到视频任务标识时可按 `output_summary.video_task_id` 跨轮关联。供应商返回的 `elapsed_seconds`、`inference_time_s` 保存在 `agent_video_jobs.details`。 |
| 子任务排队与执行 | `agent_subtasks` 按 `parent_run_id` 查找。排队是 `started_at - created_at`，执行是 `completed_at - started_at`。旧任务或从未开始的任务，`started_at` 为空。 |
| 流式执行计划 | `plan.step` 记录已经进入「执行中」的待办。用 `input_summary.step_id` 识别该次执行，`position` 是开始时的计划位置。按模型上报的状态变化计时，步骤被改写或删除时会记录为 `replanned`。 |
| 网页首段正文与终态 | `browser.first_text_rendered`、`browser.terminal_received` 的 `duration_ms` 从该网页发起 POST 算起，分别到 React 提交正文到 DOM、网页收到 SSE 终态或终态快照。每轮每项最多入库一条。刷新后恢复旧运行时没有本次提交的浏览器起点。 |

当 `input_summary.timing_source=http_request` 时，`started_at` 为 HTTPX 交给传输层之前的时间。
`output_summary.before_http_ms` 记录框架模型回调开始到该时间的耗时。
以下字段均为相对 `started_at` 的毫秒数，结束时写入，未观测到的阶段省略。

| 字段 | 记录时机 |
| --- | --- |
| `request_sent_ms` | HTTP 传输层完成 POST 请求体写入。包含连接池等待和建连时间，无法证明服务端已收到 |
| `response_headers_ms` | HTTPX 收到响应头 |
| `first_body_ms` | 客户端读取到首个非空响应体字节块，可能为心跳或元数据 |
| `first_chunk_ms` | 框架报告首个有效输出 |

对齐模型端日志时可用 `started_at + request_sent_ms` 估算客户端写完请求的时间。
`first_chunk_ms - first_body_ms` 可以帮助识别已经收到数据但尚无有效输出的情况。

```sql
SELECT event_name, status, duration_ms, input_summary, output_summary
FROM agent_event_logs
WHERE run_id = 'run_...'
ORDER BY COALESCE((input_summary->>'started_at')::timestamptz, created_at), id
```

后端启动时会补齐子任务开始时间字段和浏览器计时的去重索引。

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
same `error` object and a `usage` object containing the model token counts reported before the failure.
The counts are also available from `GET /v1/runs/{run_id}` and in failed non-streaming responses.

| Interface | HTTP status / event | Error code | Retryable | Meaning |
| --- | --- | --- | --- | --- |
| `POST /v1/runs` | `422` | `VALIDATION_FAILED` | `false` | Request body or query validation failed. |
| `POST /v1/runs` | `404` | `THREAD_NOT_FOUND` | `false` | Provided `thread_id` does not exist for the user. |
| `POST /v1/runs` | `run.failed` / JSON `status=failed` | `IMAGE_DOWNLOAD_FAILED` | depends on cause | Image URL is invalid or the image preflight download failed. |
| `POST /v1/runs` | `run.failed` / JSON `status=failed` | `ATTACHMENT_IMPORT_FAILED` | depends on cause | Source attachment could not be validated, downloaded, persisted or read in the session sandbox. |
| `POST /v1/runs` | `run.failed` / JSON `status=failed` | `MODEL_PROVIDER_FAILED` | depends on cause | Model provider or LangChain model call failed. Messages include a Chinese explanation, recovery guidance, and the redacted upstream error. Provider HTTP 4xx errors are not retryable except 408 and 429; connection failures, timeouts, and HTTP 5xx errors are retryable. |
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
