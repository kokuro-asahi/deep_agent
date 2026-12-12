# 运行环境

本技能用于当前 DeepAgent 应用的主 Agent，前端显示「短剧制作（I2V）」，
稳定 ID 为 `short-drama-production`。在新建对话时启用此 ID；内部参考文档随包加载。
新增技能后按应用部署方式重启后端，并用新对话刷新技能选择。

## 后端配置

配置由应用读取，技能不直接读取 `.env`，不保存凭证或环境专用服务地址。

| 环境变量 | 用途 |
| --- | --- |
| `AGENT_BACKEND=deepagents` | 使用支持技能的 Agent 后端 |
| `AGENT_FILESYSTEM_ROOT` | 包含 `skills/` 的项目根目录 |
| `AGENT_SKILLS_PATHS=skills` | 自动发现各目录下的 `SKILL.md` |
| `IMAGE_GENERATION_ENABLED=true` | 注册 `generate_image` |
| `VIDEO_GENERATION_ENABLED=true` | 注册现有视频工具；本技能仅使用 I2V 及查询、下载 |
| `SANDBOX_ENABLED=true` | 启用当前会话的文件、执行及交付能力 |
| `WAN_I2V_BASE_URL` | MiniMax-H3 服务根地址，当前为 `http://10.1.80.12:9216`，不带 `/v1`；保留旧变量名 |
| `WAN_I2V_CONCURRENCY=2` | 当前双 worker 服务建议两路；默认 2，配置范围 1–4 |
| `WAN_I2V_BASE_URLS` | 可选，多个独立服务根地址以逗号分隔；设置后按独立地址分配，每地址一个槽位，最多四个 |
| `VIDEO_MAX_DOWNLOAD_BYTES` | 模型原片下载上限，默认 512 MiB |

生图还依赖后端现有的 `IMAGE_API_BASE_URL`、`IMAGE_API_KEY`（服务需要时）、
`IMAGE_MODEL` 等配置；实际尺寸由该接口及 `IMAGE_DEFAULT_SIZE` 等服务端配置决定。
视频素材与结果复用当前会话的 COS 挂载，需应用既有的 COS 凭证、桶和区域配置，
以及 `SANDBOX_COS_PATH` 的会话映射。技能本身不携带这些值。

不需要配置或调用 `WAN_S2V_BASE_URL`。后端可能同时注册 S2V 工具，
不影响本技能按 I2V 路线执行。视频工具沿用后端内置注册。
本技能的 `scripts/tools.py` 只注册 `review_storyboard_images`，用应用默认多模态 LLM
进行独立图片审核，复用 `AGENT_MODEL` 及现有连接配置，无需新增审核模型的地址或密钥。
审核使用 `with_structured_output(Review, method="function_calling")`，默认模型接口须支持
多模态输入和工具调用。格式或候选编号校验失败时最多纠正一次，仍失败则不放行任何图片。
该文件是服务端的 opt-in 工具适配器，不是在沙箱执行的独立脚本。

## 工具和沙箱

主 Agent 需要文件读写、`generate_image`、`review_storyboard_images`、`submit_image_video`、
`get_video_status`、`download_video`；剪辑另需 `execute` 和 `publish_sandbox_files`。
视频调用依赖当前登录用户及会话上下文，不能把后端函数复制到独立脚本中运行。
图片审核同样由主 Agent 调用，实际图片字节按参考图、候选图的顺序传入默认 LLM，
不把只读子任务能读到图片路径误认为其已经接收到视觉输入。

并发能力需要后端版本和配置一起生效；当前服务按两路运行，四路未经过生成验收。
后端使用数据库锁分配槽位，按会话/镜头尝试标识去重，重启后保持任务与原服务的绑定。
会话内最多四个在途任务不等于四台不同物理服务器，实际执行能力由配置的服务提供；
共享模型入口可自行排队。并发槽位是视频任务容量，和子 Agent 的数量无关。

剪辑依赖当前会话沙箱中的 FFmpeg、FFprobe 和可用 H.264 编码器；
字幕烧录还需字幕滤镜和中文字体。未验证依赖时不宣称能自动完成合成或字幕。
本技能未接入 TTS，声音使用用户提供或其他已获授权工具实际生成的音频文件。

## 服务排查

维护方可通过配置的 I2V 服务根地址只读检查 `/health`、`/v1/models`、
`/openapi.json`。健康正常不等于实际视频生成与 COS 交付已端到端验证。
应用适配器通过 data URI 随 `/v1/videos` 传入素材并提交任务，再查询和下载，不调用 `/v1/files`；
生产流程使用已有工具及其任务持久化，不在沙箱直接发起 HTTP 生成请求。
