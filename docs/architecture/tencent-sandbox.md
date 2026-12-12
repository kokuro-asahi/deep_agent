# 主 Agent 接入腾讯云 AGS

本实现针对 `deepagents==0.7.35`、`e2b==2.5.0`。默认关闭，由
`SANDBOX_ENABLED=true` 开启；Agent、已有 Python callable 工具、MCP 与子 Agent
继续运行在现有服务器。主 Agent 的 `execute` 和工作文件操作进入独立 AGS 实例。
子 Agent 的文档读写通过受限文件后端进入当前会话的同一沙箱，各任务仅写自己的目录，不获得 Shell。
PPT 渲染及 PDF 转换已经迁为沙箱独立脚本；服务器只负责将产物交付给前端。

## 配置

```dotenv
AGENT_BACKEND=deepagents
SANDBOX_ENABLED=true
E2B_DOMAIN=ap-shanghai.tencentags.com
E2B_API_KEY=<AGS 控制台的 E2B 兼容 API Key>
SANDBOX_TEMPLATE=<已创建的 Custom Sandbox Template 名称>
SANDBOX_COS_MOUNT=<Template 中 COS StorageMount 的名称>
SANDBOX_COS_BUCKET=<挂载使用的 COS 桶，可与生图桶不同>
SANDBOX_COS_REGION=ap-shanghai
# 控制台路径 data/${reuse_key}，env 文件写单层花括号，避免 dotenv 插值。
SANDBOX_COS_PATH=data/{reuse_key}
SANDBOX_TTL_SECONDS=3600
SANDBOX_COMMAND_TIMEOUT_SECONDS=120
SANDBOX_USER=user
```

`SANDBOX_COS_MOUNT` 是挂载项名称，不是 Bucket 名称。先在 AGS Template 中配置
私有 COS 存储、可读写挂载及允许 AGS 访问对应 COS 前缀的 CAM 角色。挂载根目录
应专用于此应用；不要把其他 Session 的目录挂到沙箱的其他路径。

使用 AGS 新版存储模板（VolumeTemplate）挂载，配置如下：

- 存储类型 COS，选择专用桶，路径模式例如 `data/${reuse_key}`，不带尾部 `/`。
- 访问模式为单实例读写（ReadWriteOnce），回收策略为保留（Retain）。
- 沙箱工具挂载该存储模板，路径 `/workspace`，读写权限。
- 控制台 ReuseKey 输入框按提示填写变量名 `thread_id`，保存的表达式为
  `${metadata.thread_id}`；挂载名称与 `SANDBOX_COS_MOUNT` 保持一致。
- 沙箱工具使用限时模式，关闭常驻（Persistent）。常驻实例不支持修改超时，
  不会按 TTL 回收；这与 COS 文件持久化、数据卷保留是不同设置。

程序创建实例时传入 `metadata={"thread_id": thread_id}`，由工具的存储模板解析目录。
`SANDBOX_COS_MOUNT` 标识控制台中预配置的
挂载项；新版创建请求由工具继承挂载，而不是用该名称覆盖存储来源。
同一 Thread 重建实例时仍使用同一目录。Thread ID 是服务端生成的 UUID，客户端
不能任意指定新建 Thread 的 ID；查询和 Run 锁仍按 `user_id + thread_id` 校验。
COS 长期密钥不传入命令、工具参数或 Skill 包。

镜像必须提供 envd、Python/Python3、Bash、GNU coreutils（包括 `timeout`、`sync`）
和 `mountpoint`。`SANDBOX_USER` 仅支持 SDK 的 `user` / `root` 身份。
建议通过镜像和挂载权限让 `user` 可以读写 `/workspace`；初始化会检查挂载点和可写权限，
失败时拒绝执行，不降级到本地临时工作区。`root` 能绕过普通文件权限，不应据此宣称
沙箱内 `/skills` 对 root 不可修改。

配置和镜像更新后重启服务。已存在的 Session 实例记录保存原 Template / 域名；
不允许静默把一个运行中的 Session 切换到其他配置。应先让原实例到期并使用原接入配置
确认清理，再修改配置。COS 工作目录继续保留。`.env` 不会热加载。

## 文件与 Skill

- `/workspace`：需要跨 Run、跨实例保留的工作文件。脚本使用绝对路径写到此目录。
- `/skills`：主 Agent 只读访问当前 Session 选择的技能；不扫描整个宿主项目。
  首次创建实例时，将相同的选中技能包上传到沙箱同名路径。
- `/state`：DeepAgents 内部摘要和大工具结果的虚拟文件，保存在 Checkpointer。
  使用文件工具读取，不能通过沙箱 Shell 访问。

读取 Skill 说明或产生框架内部摘要不会创建沙箱。没有选择任何 Skill 的 Session
同样可使用 Shell / Python。支持独立 Python / Shell 脚本，不提供 Jupyter 内存上下文。
每次 Shell 调用独立，`cd` 和环境变量不会跨调用自动保留，默认目录是 `/workspace`。

Skill 包不能包含符号链接；所选技能文件合计大小由 `SANDBOX_SKILLS_MAX_BYTES` 限制，
默认 64 MiB（包含字体、图片等资源），在读取文件和上传前逐项检查。这是本项目的限制。
发布后的 Skill 文件应保持不变直到重启。
`enterprise-policy/scripts/tools.py:get_tools()` 继续在服务器注册 MCP 接口封装。
PPT 不再提供此入口，由主 Agent 执行 `/skills/ppt-generation/scripts/render.py`，然后调用
`publish_sandbox_files(manifest_path)`。服务器只读取当前 Session 的交付清单及文件元信息，执行同步并用 COS HEAD 确认对象存在和大小，
直接交付挂载桶里的对象，不下载、重传原文件，不执行渲染或 LibreOffice，也不把存储密钥传进沙箱。沙箱镜像应提供 Skill 的 Python 依赖、
LibreOffice 和中文字体；缺少 Python 依赖时按 Skill 说明在沙箱安装，缺少预览程序时仍交付 PPT。

`publish_sandbox_files` 只提供给主 Agent，可交付 `/workspace` 中任意已生成文件；PPT
支持 PDF 预览。最多八个文件，单文件 100MiB、PDF 预览 50MiB，拒绝目录穿越和工作区外部链接。
交付清单顶层仅允许 `version: 1` 和 `files`。普通 PDF 使用
`{"version":1,"files":[{"path":"/workspace/report.pdf"}]}`，自动提供 PDF 预览。
PPTX 的 `preview_status`、`preview_path` 以及可选的 `slide_count`、`theme`、`theme_name`
均放在 `files[]` 的文件项中，不能写在顶层；预览路径仅用于 PPTX 的 PDF 预览。
不支持 `name` / `file_name` 或其他额外字段；文件名取实际路径，需要改名时先修改文件名。
清单格式及字段路径校验失败时，工具返回带具体字段和修正示例的错误消息，主 Agent
可在同一轮修改清单、复用已生成文件后再次交付。该处理仅适用于清单输入错误，
沙箱连接失败或执行结果超时等基础设施异常仍按原规则终止本轮，不自动重试命令。
`SANDBOX_COS_BUCKET` / `SANDBOX_COS_REGION` 指定挂载桶与地域，留空时回退到 `COS_BUCKET` / `COS_REGION`。
`SANDBOX_COS_PATH` 必须与控制台存储模板的路径模式一致；`.env` 使用 `data/{reuse_key}`，
控制台使用 `data/${reuse_key}`。后端用数据库中该会话已绑定的 `storage_key` 替换变量，
再拼接解析过符号链接的 `/workspace` 相对路径；例如得到 `data/thread_x/report.csv`。
后端 COS 凭据需要挂载桶对应目录的读取权限，不能仅有生图桶的上传权限。

公开接口 `/v1` 的 SSE、JSON、消息历史和子任务产物中，`metadata.url` / `metadata.preview_url`
返回可直接访问的 HTTPS COS 签名地址，有效期一小时，`metadata.expires_at` 表示过期时间。
预览地址指定内嵌显示，下载地址保留下载行为；不需要拼接 API 服务地址或附加登录凭据。
过期后重新获取消息历史或重放 SSE，接口会按原字段重新签发链接。对象不可用或完整性校验失败时，
保留应用文件地址，访问后按原有方式返回文件错误。

数据库中的产物和已保存事件仍使用 `/v1/artifacts/sandbox/<签名描述符>/<文件名>` 持久地址，
避免保存过期的 COS 签名。内置网页 `/_ui` 继续使用这些同源路径：下载时检查用户与会话归属，
生成有效期五分钟的 COS 签名地址并 307 跳转；PDF 预览由后端以内联 PDF 返回。
直接交付的 PDF（不超过 50MiB）会自动提供预览；历史 PDF 下载地址支持 `?preview=true` 内嵌预览。

交付不再创建独立文件副本。文件被删除后下载返回 404；文件被覆盖且 ETag 或大小改变时返回 409，
需要重新交付。需要保留多个版本时应在 `/workspace` 使用不同文件名或目录。
链接描述符使用后端 COS 密钥作带用途前缀的 HMAC 签名；内置网页要求匹配的登录用户，
公开兼容接口通过签名描述符定位文件。轮换该密钥会使此前生成的应用交付链接失效。

前端在顶部提供“工作区”入口，打开独立右侧文件栏后请求 `GET /v1/threads/{thread_id}/files`。
接口先检查会话归属，再按绑定的 `storage_key` 列出挂载 COS 目录的直接子项，不创建、
连接或续期沙箱。支持 `path=/workspace/目录` 和 `cursor` 分页，每页最多 100 项，
返回文件名、工作区路径、类型、文件大小和修改时间。面板支持目录导航、加载更多、手动刷新，
当前任务结束后自动刷新；收起时不请求列表。桌面端侧栏与聊天并排，窄屏使用带遮罩的抽屉，支持关闭按钮和 Escape 收起。运行期间列表只显示已同步到存储的文件，
尚未使用沙箱的会话返回空列表。后端 COS 凭据还需允许列举挂载桶对应目录。

子 Agent 将研究报告、草稿、评审意见、JSON 和中间文件写入 `/workspace/subtasks/<task_id>/`，
只读父 agent 在分派描述中明确提供的输入路径，不能覆盖其他目录。返回摘要及核验后的 `files` 清单，
主 Agent 可直接读取、检查并执行 PPT 渲染。子 Agent 不提供 `execute` 或最终发布工具。
已有生图等服务返回的 URL 仍通过 artifacts 管道传递，不会自动下载到沙箱；需加工时由主 Agent 下载。
沙箱任务与父运行绑定，结束前等待子任务文件操作退出，详细边界见 [子 agent 设计](subagents.md#沙箱文档交付)。

## 生命周期

1. 创建 Session、构建和缓存 Graph 时不创建实例。
2. 第一次工作文件操作或执行命令时查询 `agent_session_sandboxes`。
3. 记录不存在或控制平面明确返回实例不存在时，创建实例并保存 ID，然后初始化工作区。
4. 实例存在时续时；云端成功后才更新数据库预计到期时间。
5. 每次沙箱操作重置 `SANDBOX_TTL_SECONDS` 倒计时。取值 120–86400 秒，
   最低 120 秒为本实现保活和网络调用预留余量。
6. 使用过沙箱的 Run 尚未完成且实例剩余期限不足一半时，后台续时。Run 完成时执行
   文件刷新并停止保活；实例随后由 AGS TTL 回收。无需暂停、恢复或自建空闲回收定时器。
7. 再次访问同一 Session，若实例已销毁，创建新实例挂载相同 COS 目录。

网络、鉴权、限流失败不视为“实例已销毁”。SDK 文件 API 的找不到文件错误同样
不会触发实例重建。未知结果的执行不会自动重试。失败的初始化实例会尽力销毁；
未收到创建响应的孤儿实例由有限云端 TTL 兜底，不承诺跨系统严格恰好创建一次。

E2B 2.5 对控制平面 HTTP 404 可能抛出通用 SandboxException；本适配层直接检查
SDK 控制 API 返回的 HTTP 状态。仅实例控制接口的明确 404 表示实例已不存在。
重新连接通过详情获取连接参数，不调用会续时、并在部分错误下自动恢复的
`Sandbox.connect()`；续时由 SandboxManager 显式执行。相关 SDK 内部类型依赖
锁定的 `e2b==2.5.0`，升级 SDK 时需要重新验证。

命令在沙箱内由 GNU `timeout` 限制进程组运行时间，SDK 连接超时另留清理余量。
`execute.timeout` 超过 `SANDBOX_COMMAND_TIMEOUT_SECONDS` 时仍按服务器上限执行，
当前上限会写入主 Agent 提示词。下载应使用更短的连接及总超时（例如
`curl --fail --location --connect-timeout 5 --max-time 30`）。命令返回 124/137 时保留
输出并提示可能超时；SDK 等待结果超时则终止 Run，返回 `TOOL_CALL_FAILED` 和实际
执行上限，不自动重试状态不明的命令。
禁止依赖脱离命令的后台进程；Run 结束发现 envd 仍有运行的命令时，会退役该实例。
网络故障时无法承诺远端进程已停止；异常实例先标记待核对，复用前必须确认销毁。

ReportLab 的 `TTFont` 不支持系统 Noto CJK TTC 中的 PostScript 轮廓。中文 PDF 优先
使用选中技能内已验证的 TTF；没有可用 TTF 时，可以通过
`pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))` 离线注册内置 CID 字体，
并为中文段落设置 `fontName="STSong-Light"`、`wordWrap="CJK"`。CID 方案依赖阅读器
提供中文字体；需要字体嵌入时应使用技能自带的中文 TTF，避免运行时下载大字体阻塞生成。

COS 挂载并不等于完整 rootfs 或内存快照。系统依赖来自镜像；内存变量、进程、临时
目录不跨实例保留。文件关闭、刷新、目录重命名等具体行为依赖 AGS 的 COSFS 实现。
上线前必须以实际 Template 验证“写入 → 正常关闭/刷新 → 销毁 → 新实例读回”。
服务调用 `sync`，但不把它解释成对所有 FUSE 实现的零数据丢失保证。

## 并发与重启

同一用户同一 Thread 只允许一个外部 Run；新请求在 JSON 执行或 SSE 发出响应头之前
返回 HTTP 409，错误码 `SESSION_BUSY`。不同用户 / Thread 可以并行。

使用独立 autocommit PostgreSQL 连接持有 Session advisory lock。该连接独立于业务连接池，
一个执行中的 Run 占用一个数据库连接，部署并发上限应纳入 PostgreSQL 连接预算。
进程崩溃后 PostgreSQL 自动释放锁；`agent_session_runs` 的持久记录用于识别被中断的 Run。
接管前先确认旧实例已销毁，防止旧命令与新实例同时写同一 COS 目录。

Graph 中 Backend 不保存用户 / 实例句柄。身份来自服务端构造的 `sandbox_scope`，
而不是 LLM 参数或请求 metadata。并行工具调用在当前 Run 内串行操作沙箱；
Checkpointer 继续使用原来的用户、Thread 标识。

客户端断开时同步 Graph 可能仍在执行。适配层等待已经启动的同步调用退出后再释放
Session 锁，防止新请求与旧线程同时修改 Checkpointer。服务关停不批量销毁健康实例，
停止保活后由有限云端 TTL 兜底回收。第一版不自动重跑中断的 Run。

## 验证

```bash
python -m pip install -r requirements.txt
python -m pytest -q
python -m pytest -q tests/test_sandbox_postgres.py --sandbox-postgres
```

普通单元测试禁止访问应用数据库。PostgreSQL 集成测试仅在专用随机 schema 中建表、
测试并清理，不删除应用已有表或历史记录。CI 需安装 pytest。

上线前使用测试 Template 验证 SDK 创建、续时、COS Session 子路径隔离、文件重建、
Shell/Python、选中 Skill 脚本、真实命令超时、长 Run 保活和真实断线恢复。
本地替代测试不等于真实 AGS / COS 验收。

配置完成后，可使用项目运行环境执行真实 AGS 验收：

```bash
conda run --no-capture-output -n deepagent_0734 python scripts/check_sandbox.py --report /tmp/ags-sandbox-check.json
```

该脚本不访问应用数据库，不调用模型；生成两个独立测试 Thread，最多创建三个实例。
请求 TTL 为 120 秒，验证 Shell、Python、文本和二进制读写、示例 Skill 脚本、命令超时、
续时、重新连接、跨 Thread 隔离，以及销毁后新实例读回原文件。结束时清理本次实例；
COS 的测试 Thread 目录保留小型验证文件，可在控制台核对。脚本不修改 `.env` 的 TTL。
如果误配常驻实例，120 秒不能作为自动清理保证；脚本会尝试主动销毁并报告清理结果。

这项验收不等于真实 Agent 全链路验收，也不会等待实例自然到期。接着从前端新建
Session，让主 Agent 使用 Python 写入并读取 `/workspace/check.txt`，再次提交 Run
观察实例复用，并在 Run 完成后等待实际 TTL 验证自动回收。并发锁、映射和崩溃接管
另由 PostgreSQL 集成测试验证；长 Run 和服务断线仍需结合部署环境验收。

PPT 独立脚本可以单独验收：

```bash
conda run --no-capture-output -n deepagent_0734 python scripts/check_sandbox.py --ppt --report /tmp/ags-ppt-check.json
```

该模式创建一个新实例，上传真实选中 Skill 包，请求 300 秒 TTL；镜像缺少 Python 包时
尝试在该沙箱安装依赖，执行三页演示文稿并验证 PPTX 结构、备注及可用的 PDF 预览。
结束后清理实例，COS 中保留测试文件。不修改应用配置。实际镜像构建文件在独立项目
`/opt/Workspace/CRX/deepagent_sandbox/Dockerfile`，已包含 Python 依赖、LibreOffice 和中文字体。
在该镜像项目目录执行 `docker build --platform linux/amd64 -t YOUR_TCR_IMAGE:TAG .`，
推送后更新 AGS 工具镜像。Dockerfile 的 Python 包版本应与 Skill 的 `scripts/requirements.txt` 一致。
如果网络策略禁止下载依赖，应提前在镜像安装，脚本不会回退到宿主服务器渲染。

剧本评估技能同样可独立验收：

```bash
conda run --no-capture-output -n deepagent_0734 python scripts/check_sandbox.py --script-eval --report /tmp/ags-script-eval-check.json
```

该模式使用包含字体的完整技能包，在一个新实例中检查或安装 ReportLab、pypdf、Pillow，
用新版 `input-script-evaluation` 的虚构 Markdown 示例验证 PDF、74 分、B 档、修改方案及文件交付清单，结束后清理实例。
依赖默认使用沙箱镜像构建时的腾讯云公开源，可用 `--pip-index-url` 覆盖。
它不调用模型，不把示例报告当作真实稿件评估。

电影剧本故事质量评分技能可用同样方式验收：

```bash
conda run --no-capture-output -n deepagent_0734 python scripts/check_sandbox.py --story-scoring --report /tmp/ags-story-scoring-check.json
```

该模式只上传 `input-lab-story-scoring` 技能及随包字体，在新沙箱生成带十维评分与雷达图的
虚构报告，核对 66.9 分、正文、页数及交付清单，结束后回收实例。
实际使用时在新对话选择「电影剧本故事质量评分」，由主 Agent 复用上传稿件的解析正文、
独立评分并通过 `publish_sandbox_files` 交付 PDF，无需六席子 Agent。

其余四个 Input Lab 技能可在一个新沙箱中验收：

```bash
conda run --no-capture-output -n deepagent_0734 python scripts/check_sandbox.py --input-lab --report /tmp/ags-input-lab-check.json
```

该模式只上传合规审核、尼科尔评估、小说影视改编、电影剧本创作四个技能，
请求 600 秒 TTL，按需安装沙箱依赖，检查两份 PDF、十板块 Word、编剧阶段版本与文件清单，
同步 COS 后回收实例。测试使用虚构样例和格式模板，不运行模型评估或联网研究。

| 技能目录 | 会话技能 ID | 交付方式 |
|---|---|---|
| `input-lab-audit` | `input-lab-audit` | 审核 JSON → PDF，带范围与风险分 |
| `input-lab-nicholl` | `input-lab-nicholl` | 六节 Markdown → Markdown + PDF |
| `input-lab-novel-adaptation` | `input-lab-novel-adaptation` | 十板块 Markdown → Markdown + Word |
| `input-lab-screenwriting` | `input-lab-screenwriting` | 保存或重新发布不可变的阶段 Markdown／Fountain |

小说影视化分析使用 `reviewer` 独立诊断、`writer` 撰写，需启用 `SUBAGENTS_ENABLED`；
主 Agent 核对完整成果后执行 Word 渲染与最终发布。其余三个技能不强制要求子 Agent。
全部输出均保存到 `/workspace`，经 `publish_sandbox_files` 获得真实下载链接。
小说技能原导入的中文 `name` 已规范为表中的 ID；旧中文 ID 的会话需新建后重新选择。

参考：[AGS 存储模板](https://cloud.tencent.com/document/product/1814/138792)、
[挂载存储](https://cloud.tencent.com/document/product/1814/138794)、
[停止与超时](https://cloud.tencent.com/document/product/1814/132338)。
