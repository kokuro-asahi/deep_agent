# Agent 诊断台

在仓库根目录启动，使用已安装项目依赖的 Python 3.11 或更新环境。

```bash
python scripts/run_inspector
```

访问 [本地诊断台](http://127.0.0.1:8096/)。可用 `--port 8097` 改端口。服务默认仅监听本机，无需启动业务 API、模型和前端构建流程。独立使用只需安装 `fastapi`、`uvicorn`、`psycopg[binary]`、`pydantic>=2` 和 `python-dotenv`，具体版本见根目录 requirements.txt。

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

用浏览器打开 `http://服务器IPv4地址:8096/`，用户名为 `inspector`，密码为上面输入的值。每次重新启动远程模式前都要设置密码。所有登录者均可查询日志和修改诊断台的数据库连接。HTTP Basic 不加密传输，请将端口限制在可信网络，跨公网访问请使用默认本机模式和 SSH 隧道。

在服务器执行 `curl -i http://127.0.0.1:8096/`，远程模式下未登录时应返回 401。用 `curl -u inspector -o /dev/null -sS -w '%{http_code}\n' http://127.0.0.1:8096/` 输入密码后应返回 200。首页只支持 GET，请勿用 `curl -I` 检查。若进程退出，请查看 `inspector.log` 的最后几行。

## 连接和查询

1. 首次打开显示合成示例。点击右上角「数据库连接」，选择「服务端 .env」或「手动填写」。应用从运行诊断台的机器访问 PostgreSQL，推荐使用专用只读账号。远程连接应按服务器要求配置 SSL 和证书。
2. 专用文件为 `scripts/run_inspector/.env`，配置项见 [.env.example](.env.example)。文件不存在时使用项目根目录的 `.env`，缺失字段从进程同名变量读取。只支持 `PG_HOST`、`PG_PORT`、`PG_USER`、`PG_PASSWORD`、`PG_DATABASE` 和 `PG_SSLMODE`，不读取 DATABASE_URL。
3. 手动填写后默认仅在当前页面内存中使用。勾选保存会在成功查询列表后覆盖专用文件，设置仅当前系统用户可读写。密码以明文存储，Git 已忽略该文件。项目根配置保持不变。页面刷新后重新选择连接。
4. 连接后默认加载最近一条记录。搜索框输入运行 ID、用户 ID 或会话 ID，按回车查询。选中运行后可刷新详情，未结束运行可启用每 10 秒刷新。左侧刷新按钮单独更新列表。

## 从时间线定位问题

- 「执行时间线」支持按执行方、动作和重点筛选。瀑布图可放大到 8 倍，点击色块或明细查看调用。主任务的委派时长已包含子任务执行。只有互不重叠的阶段耗时适合相加。
- 「子任务」展示排队、已执行时间和同时执行的峰值。排队长可能涉及用户额度、调度或工作进程状态，单凭队列时间不能判断线程池已耗尽。
- 「重复命令」按完整内容分组，可筛选重复项，选择任一事件作为对比基准。点击行后可核对同 ID 的请求、回调和计时。工具循环脚本遇到复用 ID 时按首次请求匹配，请以逐条事件为准。计时表示进入框架工具，远端副作用还需沙箱或产物记录确认。
- 「性能分析」展示同类区间合并后的耗时覆盖、累计耗时、首块延迟和最慢调用。「异常与重试」汇总报错和后续尝试，同一故障可能产生多条记录。
- 「流事件」按顺序分页加载，每页 50 条，单条预览 16,000 字符。同 ID 详情的事件和计时各显示前 50 条，事件正文最多 32,000 字符。日志和导出的诊断 JSON 可能含敏感内容，分享前请脱敏。导出不含数据库连接配置或按需加载的原始事件。

## 数据范围

每次查询使用新的 PostgreSQL 只读连接。运行详情在同一可重复读事务中执行上一级目录的四个 SQL 文件，各脚本独立使用保存点，单条 SQL 超时 15 秒，每份结果最多 5,000 行。运行 ID 通过绑定参数传递。时间线读取全部模式，重复比对读取整轮 Shell 事件。单独执行 SQL 文件仍使用文件内的示例 ID 和默认筛选。修改 SQL 后请重启诊断台。

账号需要对 agent_runs、agent_event_logs、agent_subtasks、agent_run_events、api_request_logs 有 SELECT 权限。旧库缺表或缺列时界面显示警告，尽可能展示已有日志。工具计时可能在运行结束后批量写入，流事件使用落库时间。示例由 sample.py 使用本机临时表生成，正常运行无需重新生成。
