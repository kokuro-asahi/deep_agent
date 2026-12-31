# Agent 诊断台

在仓库根目录启动，使用已安装项目依赖的 Python 3.11 或更新环境。

```bash
python scripts/run_inspector
```

访问 [本地诊断台](http://127.0.0.1:8096/)。可用 `--port 8097` 改端口。服务默认仅监听本机，无需启动业务 API、模型和前端构建流程。独立使用只需安装 `fastapi`、`uvicorn`、`psycopg[binary]`、`pydantic>=2` 和 `python-dotenv`，具体版本见根目录 requirements.txt。

## 数据库环境配置

在**运行诊断台的机器**上，将配置文件放在 `scripts/run_inspector/` 目录，与 [`.env.example`](.env.example) 同级。按需配置，文件名使用小写并保留开头的点。

| 右上角「数据环境」 | 用途 | 文件路径（相对仓库根目录） |
| --- | --- | --- |
| 默认 .env | 默认连接 | `scripts/run_inspector/.env` |
| dev | 开发环境 | `scripts/run_inspector/.env.dev` |
| test | 测试环境 | `scripts/run_inspector/.env.test` |
| prod | 生产环境 | `scripts/run_inspector/.env.prod` |
| 示例数据 | 离线查看 | 无需配置，不连接数据库 |

在仓库根目录执行以下命令可创建三个环境的配置模板。已有文件会保留。

```bash
(
  cd scripts/run_inspector || exit 1
  umask 077
  for env in dev test prod; do
    if [ ! -e ".env.$env" ]; then
      cp .env.example ".env.$env"
    fi
  done
)
```

分别编辑每个文件，填入对应数据库的连接参数。以 `.env.dev` 为例，以下值仅作示范。

```dotenv
PG_HOST=db-dev.example.com
PG_PORT=5432
PG_DATABASE=agent_dev
PG_USER=agent_reader
PG_PASSWORD='替换为开发库只读账号的密码'
PG_SSLMODE=prefer
```

诊断台只读取上面六个 `PG_*` 字段，不读取 `DATABASE_URL`。`PG_DATABASE` 和 `PG_USER` 必填。建议每个环境使用独立的只读账号，按数据库要求配置 SSL 和证书。配置文件中的密码为明文，Git 已忽略这些文件。

- **dev、test、prod** 各自只读取表中对应的文件，不从默认配置、其他环境或进程的 `PG_*` 变量补齐字段。
- **默认 .env** 优先读取 `scripts/run_inspector/.env`。仅当该文件不存在时，才读取仓库根目录的 `.env`，并从进程同名变量补齐缺失字段。

保存后刷新诊断台页面，在右上角选择目标环境。只改配置文件无需重启服务。显示「未配置」时，请检查文件名、位置、读取权限和字段格式。环境可选仅表示配置通过校验，看到「已连接 · 只读」才表示运行列表查询成功。

## 在服务器上后台运行

在仓库根目录执行一条命令即可后台启动，已进入 `scripts/run_inspector` 时直接执行 `./start.sh`。

```bash
./scripts/run_inspector/start.sh
```

脚本自动查找诊断台目录或仓库根目录的 `.venv_inspector`，也可复用已激活的虚拟环境、项目 `.venv` 或系统 Python。需要 Bash 和 curl。默认监听 `0.0.0.0:8096`，如需换端口可用 `INSPECTOR_PORT=8097 ./start.sh`。脚本检查服务就绪后显示进程号，重复执行不会重复启动。日志追加到 `scripts/run_inspector/inspector.log`。

首次启动按提示设置登录密码，脚本会将其明文保存在当前用户的 `~/.config/deep_agent/inspector.password`（权限 600），下次自动读取。若已设置环境变量 `INSPECTOR_PASSWORD`，则优先使用该值且不写入文件。访问 `http://服务器IPv4地址:8096/`，用户名为 `inspector`。HTTP 不加密，请仅在可信内网或 VPN 中使用。

### 手动启动

如果当前目录已是 `scripts/run_inspector`，激活虚拟环境后直接运行 `python .`。在这个目录再次指定 `scripts/run_inspector` 会导致路径重复，Python 以状态码 2 退出。

需要通过服务器 IPv4 地址访问时，在可信内网或 VPN 中使用以下 Bash 命令。先输入独立的诊断台登录密码，避免复用数据库密码。

```bash
read -rsp '设置诊断台访问密码: ' INSPECTOR_PASSWORD && echo
export INSPECTOR_PASSWORD
nohup python . --host 0.0.0.0 --port 8096 > inspector.log 2>&1 < /dev/null &
unset INSPECTOR_PASSWORD
tail -n 30 inspector.log
```

用浏览器打开 `http://服务器IPv4地址:8096/`，用户名为 `inspector`，密码为上面输入的值。每次重新启动远程模式前都要设置密码。所有登录者均可查询已配置环境的日志，包括已配置的生产环境。HTTP Basic 不加密传输，请将端口限制在可信网络，跨公网访问请使用默认本机模式和 SSH 隧道。

在服务器执行 `curl -i http://127.0.0.1:8096/`，远程模式下未登录时应返回 401。用 `curl -u inspector -o /dev/null -sS -w '%{http_code}\n' http://127.0.0.1:8096/` 输入密码后应返回 200。首页只支持 GET，请勿用 `curl -I` 检查。若进程退出，请查看 `inspector.log` 的最后几行。

## 连接和查询

首次打开自动连接「默认 .env」。右上角可切换环境，刷新时仅在当前标签页恢复环境名。浏览器不接收数据库登录配置，接口也不接受手动连接参数。未配置的环境不可选，连接失败时不会切换到其他库。示例数据可从同一菜单打开。

文件名和配置示例见[数据库环境配置](#数据库环境配置)。升级 Python 代码后需要重启诊断台，重复执行启动脚本只检查已运行的进程。

左侧用户 ID 精确匹配，留空查询所有用户。可叠加运行或会话 ID 模糊搜索、状态筛选，每页 30 条。按回车或点击「筛选」后自动打开第一条匹配记录。用户筛选不提供访问权限隔离。切换环境时清空旧结果和筛选条件。

## 从时间线定位问题

- 「执行时间线」支持按执行方、动作和重点筛选。瀑布图可放大到 8 倍，点击色块或明细查看调用。主任务的委派时长已包含子任务执行。只有互不重叠的阶段耗时适合相加。
- 点击模型记录查看 HTTP 阶段、首块时间、整轮用户输入和助手回复。单次模型完整请求及回复没有存入计时表。业务服务部署新版 `app/run_timing.py` 后，新的模型记录可通过 `output_summary.tool_call_ids` 对照工具调用。旧记录按同一执行方的相邻时间展示线索，没有直接关联时会明确提示。
- 主任务工具详情按运行 ID 和工具调用 ID 展示命令、参数、输出、失败信息及原始回调。未找到流事件时尝试读取消息记录。子任务没有独立流事件时只展示计时摘要。
- 「子任务」展示排队、已执行时间和同时执行的峰值。排队长可能涉及用户额度、调度或工作进程状态，单凭队列时间不能判断线程池已耗尽。
- 「重复命令」按完整内容分组，可筛选重复项，选择任一事件作为对比基准。点击行后可核对同 ID 的请求、回调和计时。工具循环脚本遇到复用 ID 时按首次请求匹配，请以逐条事件为准。计时表示进入框架工具，远端副作用还需沙箱或产物记录确认。
- 「性能分析」展示同类区间合并后的耗时覆盖、累计耗时、首块延迟和最慢调用。「异常与重试」汇总报错和后续尝试，同一故障可能产生多条记录。
- 「流事件」按顺序分页加载，每页 50 条，单条预览 16,000 字符。同 ID 详情的事件和计时各显示前 50 条，事件正文最多 32,000 字符。日志和导出的诊断 JSON 可能含敏感内容，分享前请脱敏。导出不含数据库连接配置或按需加载的原始事件。

## 数据范围

每次查询使用新的 PostgreSQL 只读连接。运行详情在同一可重复读事务中执行上一级目录的四个 SQL 文件，各脚本独立使用保存点，单条 SQL 超时 15 秒，每份结果最多 5,000 行。运行 ID 通过绑定参数传递。时间线读取全部模式，重复比对读取整轮 Shell 事件。单独执行 SQL 文件仍使用文件内的示例 ID 和默认筛选。修改 SQL 后请重启诊断台。

账号需要对 agent_runs、agent_event_logs、agent_subtasks、agent_run_events、api_request_logs 有 SELECT 权限。读取整轮对话和备用工具记录还需要 agent_messages 的 SELECT 权限，缺少时其他查询仍可用。每轮对话最多显示 10 条，每条预览 16,000 字符。旧库缺表或缺列时界面显示警告，尽可能展示已有日志。工具计时可能在运行结束后批量写入，流事件使用落库时间。示例由 sample.py 使用本机临时表生成，正常运行无需重新生成。
