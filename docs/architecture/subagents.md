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

完整短剧任务的一个合理流程是：writer 完成草稿 → reviewer 检查实际草稿 → 主 agent 修订和交付。
多个独立创作方案或资料主题可以同轮并行。不能在草稿尚不存在时，把依赖草稿的评审与写作同时启动。
简单问答直接完成；四种子 agent 是能力类型，并发上限是资源限制，都不要求每次固定启动四个任务。

## 任务描述与上下文

每次 `task.description` 应包含目标、必要背景、输入材料、约束、交付格式和验收标准。
默认使用 isolated 语义，子任务不复制整段聊天历史、父任务中间工具日志或其他子任务上下文。
父会话角色与系统约束通过已认证的运行配置显式传入，不能由模型指定其他用户、会话或授权技能。
依赖任务所需的前序材料必须由主 agent 在下一次描述中明确提供。

子任务向父 agent 返回 task_id、类型、终态、成果正文、错误、真实文件元数据和用量。
内部搜索及工具执行过程保留在子图中，不注入父 agent。文件沿用现有 artifact 事件与历史消息保存机制。
正文属于待核查的数据，不具有覆盖原始用户指令的权限。

## 提示词与工具边界

提示词是独立 Markdown 文件，位于 `app/prompts/subagents/`，代码只保存选择条件和元数据。

| 类型 | 选择时机 | 主要交付 | 工具与技能 |
|---|---|---|---|
| general-purpose | 独立综合任务，其他专用类型不适合 | 可复用成果及限制 | 当前会话授权的业务工具和技能 |
| researcher | 查资料、核查事实、整理来源 | 结论、依据、来源和不确定性 | 时间、网络/制度检索、只读文件；仅显式启用的制度技能 |
| writer | 文案、剧本、方案、任务要求的文件 | 完整文稿或真实文件链接 | 当前会话授权的业务工具和技能；只有任务需要时才生图或生成 PPT |
| reviewer | 已有实际成果需要检查 | 验收结论、具体问题和修正建议 | 时间、检索、只读文件；不生成文件，不覆盖草稿 |

所有类型均不能分派其他 agent。主 agent 保留选择能力、决定依赖顺序和最终验收的责任。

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
- 子任务失败仍正常返回状态，主 agent 根据结果继续；上下文失效而停止的任务不得自动重建。
- 执行超时、进程中断等失败不自动重放，以免重复发生外部操作。
- 会话上下文重置或账号停用后，排队中的旧任务进入 `cancelled`，运行中的旧任务经 `cancelling` 停止。迟到正文不作为成功成果展示。
- 自动停止不能撤回已发出的同步工具调用，也不回滚已生成文件。返回的实际文件可保留供用户查看。
- 任务读写按用户、会话和上下文版本隔离；不提供前端取消入口、取消 API 或模型取消工具。

父 agent 在本次请求内等待原生 task 结果，SSE 每 15 秒发送心跳，前端独立更新任务进度。
队列 worker 属于独立运行，当前进度来自任务表轮询，不把它伪装成父图的嵌套 namespace 流。
SSE 使用单个生产任务驱动整段运行，保持跨 yield 的请求和运行 ContextVar 上下文一致。
前端不启动或推进编排，不修改用户草稿来伪造“汇总”请求。
父请求断开后已经提交的 worker 任务仍可完成；结果保留，但父请求重放和自动唤醒不属于本次实现。

## 界面与验证

聊天工作区保持四行：顶部栏、进度区域、可滚动消息区、输入区。
计划与子任务位于同一个高度受限的进度区域；无子任务时不显示空面板。
界面只展示进度和成果，无需用户点击任何编排按钮。

验证包含原生 task 的 JSON/流式结果回传、独立任务并行、依赖任务顺序、上下文失效清理、只读任务 API、
工具范围、无递归分派、真实 PostgreSQL 的原子领取/配额/幂等性，以及桌面和手机浏览器布局。
