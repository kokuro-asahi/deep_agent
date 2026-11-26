# 子 agent 执行设计

目标：用户提交一次总需求，主 agent 自动分解、并行执行独立任务、处理依赖、检查成果并交付。
前端只展示真实任务状态和成果；分派、执行、检查和汇总全自动完成。

## 官方接口与实现选择

核对项目安装的 `deepagents==0.7.35` 源码及官方说明：

- [Subagents](https://docs.langchain.com/oss/python/deepagents/subagents)：`SubAgent` 与 `CompiledSubAgent` 通过 `task` 调用，结果自动回到父 agent；同轮多个调用可以并行。
- [Async subagents](https://docs.langchain.com/oss/python/deepagents/async-subagents)：独立后台会话使用 Agent Protocol 服务；同部署 ASGI 传输也需要 Agent Server 的图注册与运行环境。
- [Streaming](https://docs.langchain.com/oss/python/deepagents/streaming)：原生嵌套子图可通过 namespace 分开显示消息和进度。

本项目当前是 FastAPI + 自定义 SSE + PostgreSQL Saver，不是 Agent Server。
本次采用官方 `CompiledSubAgent` 扩展点注册本地队列 Runnable，由原生 `task`
负责分派协议、并行工具调用和 `ToolMessage` 回传。队列承担本应用的持久记录、并发限制、
执行租约。它属于应用扩展，不冒充官方 `AsyncSubAgent` 的生命周期实现。

实际 worker 使用 `create_agent` 构建显式的子图，这也是官方 `CompiledSubAgent`
支持的图类型。按需添加 DeepAgents 的 filesystem、skills、summarization 中间件，
以及角色、计划和模型拒绝处理中间件；不创建默认通用子 agent，因此不存在递归 `task` 工具。
这也避免为了隐藏默认工具而修改模型全局 profile，从而影响其他会话。

将来确实需要主 agent 在后台任务运行时持续交互、中途追加指令、跨服务 worker 或完成后自动唤醒时，
应迁移到官方 `AsyncSubAgent` + Agent Server。当前实现不提供这些接口。

## 执行链

```mermaid
sequenceDiagram
    participant U as 用户
    participant M as 主 agent
    participant T as 原生 task / CompiledSubAgent
    participant Q as PostgreSQL 队列
    participant W as 子任务执行器
    U->>M: 提交总需求
    M->>T: 多个独立任务（同一轮并行调用）
    T->>Q: 保存任务和父运行、工具调用标识
    W->>Q: 原子领取任务
    W->>W: 执行独立子图
    W->>Q: 更新计划、用量、结果与文件
    Q-->>T: 各任务进入终态
    T-->>M: 每次 task 的 ToolMessage 结果
    M->>T: 按实际前序结果分派依赖任务（需要时）
    T-->>M: 后续结果
    M-->>U: 检查并汇总交付
```

长篇任务的提示词要求先列出原始交付范围中的可验收单元，必要时先保存统一设定和总纲，
再按章节或集数拆分 writer 子任务；独立部分并行、有依赖的部分顺序执行。
每完成一个小单元就调用文件工具保存，分别写在自己的任务目录，最后由主 agent 合并。
完整短剧任务的一个合理流程是：统一设定与总纲 → 分批撰写并保存各集 → reviewer 检查实际草稿 → 主 agent 修订和交付。
多个独立创作方案或资料主题可以同轮并行。不能在草稿尚不存在时，把依赖草稿的评审与写作同时启动。
简单问答直接完成；四种子 agent 是能力类型，并发上限是资源限制，都不要求每次固定启动四个任务。

## 任务描述与上下文

每次 `task.description` 应包含目标、必要背景、输入材料、约束、交付格式和验收标准。
默认使用 isolated 语义，子任务不复制整段聊天历史、父任务中间工具日志或其他子任务上下文。
父会话角色与系统约束通过已认证的运行配置显式传入，不能由模型指定其他用户、会话或授权技能。
依赖任务所需的前序材料必须由主 agent 在下一次描述中明确提供。

子任务向父 agent 返回 task_id、类型、终态、成果正文、错误、真实文件元数据和用量。
沙箱启用时，成果正文是最多 2000 字符的摘要，完整最终回复保存为子任务目录中的 `final_response.md`；
`files` 返回经沙箱核验的文件路径与字节数，和供前端下载的 `artifacts` 分开。
内部搜索及工具执行过程保留在子图中，不注入父 agent。文件沿用现有 artifact 事件与历史消息保存机制。
正文属于待核查的数据，不具有覆盖原始用户指令的权限。

## 提示词与工具边界

提示词是独立 Markdown 文件，位于 `app/prompts/subagents/`，代码只保存选择条件和元数据。

| 类型 | 选择时机 | 主要交付 | 工具与技能 |
|---|---|---|---|
| general-purpose | 独立综合任务，其他专用类型不适合 | 可复用成果及限制 | 当前会话授权的业务工具和技能 |
| researcher | 查资料、核查事实、整理来源 | 研究报告、依据、来源和不确定性 | 时间、网络/制度检索；仅显式启用的制度技能；材料只读，可写自己的成果目录 |
| writer | 文案、剧本、方案、任务要求的文件 | 完整文稿、逐页 JSON 等 | 当前会话授权的业务工具和技能；脚本渲染和最终发布由主 agent 执行 |
| reviewer | 已有实际成果需要检查 | 评审报告、问题和修正建议 | 时间、检索；材料只读，可写自己的评审目录，不覆盖原稿 |

所有类型均不能分派其他 agent。主 agent 保留选择能力、决定依赖顺序和最终验收的责任。

## 沙箱文档交付

开启 `SANDBOX_ENABLED` 后，子 agent 通过受限文件后端访问父运行的同一个会话沙箱，
不是在服务器磁盘写工作文件，也不是自动共享独立子图的 `StateBackend`。

- 写入仅允许 `/workspace/subtasks/<task_id>/`。研究、写作、评审和通用任务均可保存自己的成果。
- 输入授权从父 agent 的 `task.description` 中提取明确的 `/workspace/...` 路径。
  路径用反引号包围时支持空格；目录路径必须以 `/` 结尾才授予整个子树的读取权限。
  没有被明确提供的其他文件、相邻子任务目录、父工作区文件均不可读写。
- 子图只暴露文件读写、列举和检索工具，不提供 `execute`、删除、最终发布或递归分派工具。
  沙箱内的符号链接与非普通文件会被拒绝；每次操作校验用户、会话、上下文版本、任务归属、运行状态和租约。
- 全文和中间成果保存为 Markdown、JSON 等文件，最终回复给摘要和路径；执行器另存完整最终回复，
  收集实际文件清单并同步到挂载 COS，再将 `files` 回传主 agent。内部上下文卸载文件也在任务目录的 `.internal/` 下。
- 主 agent 使用 `read_file` 检查文档，后续评审明确传入前序文件路径；PPT 等脚本继续由主 agent 在沙箱执行，
  成品通过 `publish_sandbox_files` 发布。普通子任务文档可在已有工作区目录中查看其文件记录。
- 沙箱关闭时保留原有文本返回方式和研究/评审的只读文件工具。

共享文件并不要求子 agent 获得 Shell。这个选择与官方的
[简短结果和文件卸载](https://docs.langchain.com/oss/python/deepagents/subagents#return-concise-results)、
[共享文件后端](https://docs.langchain.com/oss/python/deepagents/backends#statebackend)原则一致；
具体的任务目录、输入授权和数据库队列是本项目实现。

## 状态、并发与自动清理

```text
pending → running → completed / failed
pending → cancelled
running → cancelling → cancelled
```

- `SUBAGENT_CONCURRENCY` 默认 4，范围 1–16，按后端进程计算；多进程总容量相加。
- `SUBAGENT_MAX_PENDING` 默认 32，限制单账号排队、运行及取消中的任务总数。
- `SUBAGENT_TIMEOUT_SECONDS` 默认 600，从 worker 开始执行时计时。排队时间不计入执行超时。
- worker 原子领取任务并维护租约；同一次父运行的同一 `task` 调用标识对应同一队列记录，重试不会重复创建任务。
- 沙箱任务记录 `sandbox_worker_id`，只能由持有父运行 RunGuard 的同进程 worker 领取，
  复用父运行的操作锁串行化文件访问；排队期间也维持租约，失去进程或父运行后不重放。
- 子任务失败仍正常返回状态，主 agent 根据结果继续；上下文失效而停止的任务不得自动重建。
- 子任务超时或异常时，在任务访问权限仍有效的情况下尽力收集并同步已保存的文件，随失败结果返回 `files`；
  文件盘点失败不覆盖原始错误，任务仍为失败，不自动创建成功回复。取消或上下文失效不放宽文件访问校验。
- 提示词要求主 agent 读取部分成果并按原验收标准检查，只补做缺失或不合格单元；续做描述显式授权前序文件路径，
  新文件仍写在新任务目录。不能为了重试自行缩减原交付范围。拆分、分段写入与补做由模型按提示词决定，
  当前没有程序强制的章节完成记录或自动断点续跑。
- 执行超时、进程中断等失败不自动重放，以免重复发生外部操作。
- 账号停用后，排队中的任务进入 `cancelled`，运行中的任务经 `cancelling` 停止。迟到正文不作为成功成果展示。
- 自动停止不能撤回已发出的同步工具调用，也不回滚已生成文件。返回的实际文件可保留供用户查看。
- 任务读写按用户、会话和上下文版本隔离；不提供前端取消入口、取消 API 或模型取消工具。

父 agent 在后台执行协程中等待原生 task 结果，SSE 空闲时每 15 秒发送心跳，前端独立更新任务进度。
队列 worker 属于独立运行，当前进度来自任务表轮询，不把它伪装成父图的嵌套 namespace 流。
POST 创建并保存运行后返回 202；后台运行管理器持有执行协程、RunGuard 与沙箱生命周期，
使用单个生产任务驱动整段运行，保持跨 yield 的请求和运行 ContextVar 上下文一致。
输出事件按顺序写入 `agent_run_events`，GET SSE 从数据库订阅，支持事件编号回放和跨 API 进程读取。
前端不启动或推进编排，不修改用户草稿来伪造“汇总”请求。
页面断开、刷新、退出登录和切换会话均只取消订阅，主任务和沙箱子任务继续执行。
沙箱任务随父运行实际结束或服务停止而停止，
取消并等待正在进行的文件操作结束后，才清理沙箱和释放 RunGuard，防止迟到写入下一轮运行。
恢复页面只重放进度事件，不重放任务。服务进程重启后的自动续跑和自动唤醒不属于本次实现。

## 界面与验证

聊天工作区保持四行：顶部栏、进度区域、可滚动消息区、输入区。
计划与子任务位于同一个高度受限的进度区域；无子任务时不显示空面板。
界面只展示进度和成果，无需用户点击任何编排按钮。

验证包含原生 task 的 JSON/流式结果回传、独立任务并行、依赖任务顺序、上下文失效清理、只读任务 API、
工具范围、无递归分派、真实 PostgreSQL 的原子领取/配额/幂等性，以及桌面和手机浏览器布局。
`tests/test_subagent_workspace.py` 覆盖真实 agent 文件工具、父子文档交付的 JSON/SSE 链、
目录及符号链接隔离、并行任务和父运行结束清理；`tests/test_subagents_postgres.py` 覆盖进程绑定及访问校验 SQL。
