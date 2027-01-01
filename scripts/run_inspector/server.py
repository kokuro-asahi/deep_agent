"""Read-only run inspector, independent of app.main and its startup hooks."""

import base64
import os
import re
import secrets
from contextlib import contextmanager
from datetime import date
from functools import lru_cache
from ipaddress import IPv4Address
from pathlib import Path
from typing import Literal

import psycopg
from dotenv import dotenv_values
from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from psycopg.rows import dict_row
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    ValidationError,
    field_validator,
)

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parent
LOCAL_ENV = HERE / ".env"
ROOT_ENV = SCRIPTS.parent / ".env"
FILES = {
    "summary": "diagnose_run.sql",
    "timeline": "run_timeline.sql",
    "tools": "run_tool_loops.sql",
    "repeat": "run_repeat_check.sql",
}
MAX_ROWS = 5000


class Database(BaseModel):
    model_config = ConfigDict(extra="forbid")
    host: str = Field(min_length=1, max_length=255)
    port: int = Field(default=5432, ge=1, le=65535)
    database: str = Field(min_length=1, max_length=128)
    user: str = Field(min_length=1, max_length=128)
    password: SecretStr = Field(default=SecretStr(""), max_length=4096)
    sslmode: Literal["disable", "prefer", "require", "verify-ca", "verify-full"] = (
        "prefer"
    )

    @field_validator("host", "database", "user")
    @classmethod
    def simple_field(cls, value):
        if not value.strip() or any(ch in value for ch in "\r\n\0"):
            raise ValueError("Invalid field")
        return value.strip()

    @field_validator("host")
    @classmethod
    def tcp_only(cls, host):
        if any(ch in host for ch in "/,\\@") or host.startswith("."):
            raise ValueError("Use a TCP hostname")
        return host


class Query(BaseModel):
    model_config = ConfigDict(extra="forbid")
    env: Literal["default", "dev", "test", "prod"] = "default"


class Recent(Query):
    search: str = Field(default="", max_length=200)
    status: str = Field(default="", max_length=32)
    offset: int = Field(default=0, ge=0, le=1000000)
    user_id: str = Field(default="", max_length=256)


class Stats(Query):
    period: Literal["day", "week", "month"] = "day"
    start: date
    end: date
    user_id: str = Field(default="", max_length=256)


class Inspect(Query):
    run_id: str = Field(min_length=1, max_length=200)


class Detail(Inspect):
    event_id: int = Field(gt=0, le=2**63 - 1)


class Call(Inspect):
    call_id: str = Field(min_length=1, max_length=512)


class Events(Inspect):
    after: int = Field(default=0, ge=0, le=2**63 - 1)


def environment(env="default"):
    # A named environment never inherits credentials from another file.
    if env not in ("default", "dev", "test", "prod"):
        raise HTTPException(422, "未知环境。")
    if env == "default":
        path = LOCAL_ENV if LOCAL_ENV.exists() else ROOT_ENV
    else:
        path = LOCAL_ENV.with_name(f".env.{env}")
        if not path.is_file():
            raise HTTPException(
                422, f"未配置 {env} 环境，请检查 scripts/run_inspector/.env.{env}。"
            )
    try:
        values = dotenv_values(path, interpolate=False) if path.is_file() else {}
    except (OSError, UnicodeError):
        raise HTTPException(422, "无法读取服务端环境配置。") from None

    def read(name, default=""):
        key = "PG_" + name.upper()
        return values.get(key, os.getenv(key, default) if path == ROOT_ENV else default)

    try:
        return Database(
            host=read("host", "127.0.0.1"),
            port=read("port", "5432"),
            database=read("database"),
            user=read("user"),
            password=read("password"),
            sslmode=read("sslmode", "prefer"),
        )
    except ValidationError:
        raise HTTPException(422, f"服务端 {path.name} 缺少有效的 PG_* 配置。") from None


@contextmanager
def connection(db):
    try:
        with psycopg.connect(
            host=db.host,
            port=db.port,
            dbname=db.database,
            user=db.user,
            password=db.password.get_secret_value(),
            sslmode=db.sslmode,
            connect_timeout=5,
            application_name="deep_agent_inspector",
            row_factory=dict_row,
            options="-c default_transaction_read_only=on -c statement_timeout=15000 -c lock_timeout=2000",
        ) as conn:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            conn.execute("SET LOCAL TIME ZONE 'Asia/Shanghai'")
            yield conn
    except psycopg.Error as exc:
        raise HTTPException(400, sql_error(exc)) from None
    except (ValueError, UnicodeError):
        raise HTTPException(
            400, "无法解析连接信息或数据库返回值，请检查配置及编码。"
        ) from None


def sql_error(exc):
    if isinstance(exc, psycopg.errors.UndefinedTable):
        return "缺少所需数据表，请核对业务库和表结构版本。"
    if isinstance(exc, psycopg.errors.UndefinedColumn):
        return "数据库字段与当前脚本不兼容，请核对版本。"
    if isinstance(exc, psycopg.errors.InsufficientPrivilege):
        return "当前账号缺少表的读取权限。"
    if isinstance(exc, (psycopg.errors.QueryCanceled, psycopg.errors.LockNotAvailable)):
        return "查询超时或表正被锁定，请稍后再试。"
    if isinstance(exc, psycopg.OperationalError):
        return "连接失败，请检查主机、端口、数据库、账号、密码和 SSL 配置。"
    return f"查询失败（SQLSTATE {exc.sqlstate or '未知'}），请检查数据库版本和日志。"


@lru_cache
def script(key):
    source = (SCRIPTS / FILES[key]).read_text(encoding="utf8").replace("%", "%%")
    # Preserve standalone SQL defaults and bind all user input as parameters.
    source, n = re.subn(r"'run_[0-9a-f]{32}'", "%s", source)
    if n != 1:
        raise ValueError("Missing unique run placeholder")
    if key == "timeline":
        if "'focus'::text AS view_mode" not in source:
            raise ValueError("Missing view_mode")
        source = source.replace(
            "'focus'::text AS view_mode", "'all'::text AS view_mode"
        )
    if key == "repeat":
        source, n = re.subn(
            r"ARRAY\[[0-9, ]+\]::bigint\[\] AS selected",
            "NULL::bigint[] AS selected",
            source,
        )
        if n != 1:
            raise ValueError("Missing event selection")
    return source


RUN_COLUMNS = """run_id, user_id, thread_id, status, created_at, completed_at,
    round(extract(epoch FROM coalesce(completed_at,now()) - created_at),3) AS seconds"""


def add_prompts(conn, runs, limit):
    """Look up only the visible runs, keeping message access optional on older databases."""
    if not runs:
        return []
    warnings = []
    by_id = {r["run_id"]: r for r in runs}
    rows = optional_rows(
        conn,
        """
        SELECT r.run_id, left(first_prompt.title, 200) AS session_title,
               left(prompt.body, %s) AS user_input, length(prompt.body) > %s AS input_truncated
        FROM agent_runs r
        LEFT JOIN LATERAL (
            SELECT block->>'text' AS title
            FROM agent_messages m
            CROSS JOIN LATERAL jsonb_array_elements(
                CASE WHEN jsonb_typeof(m.content)='array' THEN m.content ELSE '[]'::jsonb END
            ) WITH ORDINALITY AS parts(block, ord)
            WHERE m.user_id=r.user_id AND m.thread_id=r.thread_id AND m.role='user'
              AND block->>'type'='text' AND block->>'text' ~ '[^[:space:]]'
            ORDER BY m.sequence, m.message_order, m.id, ord LIMIT 1
        ) first_prompt ON true
        LEFT JOIN LATERAL (
            SELECT string_agg(block->>'text', E'\\n' ORDER BY m.sequence, m.message_order, m.id, ord) AS body
            FROM agent_messages m
            CROSS JOIN LATERAL jsonb_array_elements(
                CASE WHEN jsonb_typeof(m.content)='array' THEN m.content ELSE '[]'::jsonb END
            ) WITH ORDINALITY AS parts(block, ord)
            WHERE m.user_id=r.user_id AND m.thread_id=r.thread_id
              AND m.run_id=r.run_id AND m.role='user' AND block->>'type'='text'
        ) prompt ON true
        WHERE r.run_id=ANY(%s)
        """,
        (limit, limit, list(by_id)),
        warnings,
    )
    for row in rows:
        by_id[row["run_id"]].update(row)
    missing = [r["run_id"] for r in rows if not r["session_title"]]
    if missing:
        for row in optional_rows(
            conn,
            """SELECT r.run_id, left(t.agent_role, 200) AS session_title
               FROM agent_runs r JOIN agent_threads t USING (user_id, thread_id)
               WHERE r.run_id=ANY(%s)""",
            (missing,),
            warnings,
        ):
            by_id[row["run_id"]].update(row)
    return warnings


def recent(conn, q):
    term = q.search.strip()
    rows = conn.execute(
        f"""
        SELECT {RUN_COLUMNS} FROM agent_runs
        WHERE (%s='' OR status=%s)
          AND (%s='' OR user_id=%s)
          AND (%s='' OR strpos(lower(run_id),lower(%s))>0 OR strpos(lower(thread_id),lower(%s))>0)
        ORDER BY created_at DESC,run_id DESC LIMIT 31 OFFSET %s
    """,
        (
            q.status,
            q.status,
            q.user_id.strip(),
            q.user_id.strip(),
            term,
            term,
            term,
            q.offset,
        ),
    ).fetchall()
    runs = rows[:30]
    warnings = add_prompts(conn, runs, 300)
    return {"runs": runs, "more": len(rows) > 30, "warnings": warnings}


def conversation_stats(conn, q):
    # The connection uses Asia/Shanghai for both calendar boundaries and grouping.
    rows = conn.execute(
        """
        SELECT date_trunc(%s, created_at)::date AS period,
               count(*) FILTER (WHERE status='completed') AS success,
               count(*) FILTER (WHERE status='failed') AS failed
        FROM agent_runs
        WHERE created_at >= %s::date AND created_at < %s::date + 1
          AND status IN ('completed','failed') AND (%s='' OR user_id=%s)
        GROUP BY 1 ORDER BY 1 DESC
        """,
        (q.period, q.start, q.end, q.user_id.strip(), q.user_id.strip()),
    ).fetchall()
    return {"rows": rows}


def inspect_run(conn, run_id):
    run = conn.execute(
        f"""SELECT {RUN_COLUMNS},usage,error FROM agent_runs WHERE run_id=%s""",
        (run_id,),
    ).fetchone()
    if not run:
        raise HTTPException(404, "找不到该运行记录。")
    result = {"run": run, "warnings": {}, "truncated": []}
    warnings = add_prompts(conn, [run], 16000)
    if warnings:
        result["warnings"]["会话标题与输入"] = " ".join(warnings)
    for key, filename in FILES.items():
        result[key] = []
        try:
            with conn.transaction():
                sql = script(key).strip().rstrip(";")
                rows = conn.execute(
                    f"SELECT * FROM ({sql}) AS report LIMIT {MAX_ROWS + 1}", (run_id,)
                ).fetchall()
                if key == "repeat":
                    # The standalone comparison with event 39 is replaced by a selectable baseline.
                    for row in rows:
                        row.pop("参数同39", None)
                        row.pop("结果同39", None)
                result[key] = rows[:MAX_ROWS]
                if len(rows) > MAX_ROWS:
                    result["truncated"].append(filename)
        except psycopg.Error as exc:
            result["warnings"][filename] = sql_error(exc)
        except (ValueError, OSError):
            result["warnings"][filename] = "脚本缺失或参数位置已变更。"
    if FILES["timeline"] in result["warnings"]:
        # Legacy deployments may predate the subtask and SSE tables.
        try:
            with conn.transaction():
                rows = conn.execute(
                    """
                    SELECT to_char(created_at,'HH24:MI:SS.MS') AS "开始或事件时间",
                           round(extract(epoch FROM created_at-%s::timestamptz),3) AS "第几秒",
                           duration_ms/1000.0 AS "耗时秒", event_name AS "动作", status AS "状态",
                           coalesce(input_summary->>'task_id',input_summary->>'agent','主') AS "执行方",
                           CASE WHEN status IN ('failed','error','timeout','blocked','interrupted')
                                THEN '异常' ELSE '事件' END AS "重点",
                           concat_ws(' · ','日志记录时间',left(error->>'message',500)) AS "说明",
                           id::text AS "关联ID"
                    FROM agent_event_logs WHERE run_id=%s ORDER BY created_at,id LIMIT %s
                """,
                    (run["created_at"], run_id, MAX_ROWS + 1),
                ).fetchall()
                result["timeline"] = rows[:MAX_ROWS]
                if len(rows) > MAX_ROWS:
                    result["truncated"].append("agent_event_logs")
                result["legacy"] = True
        except psycopg.Error as exc:
            result["warnings"]["agent_event_logs"] = sql_error(exc)
    return result


def stream_events(conn, run_id, after):
    rows = conn.execute(
        """
        SELECT sequence, created_at, event, left(data::text, 16000) AS payload,
               length(data::text)>16000 AS truncated
        FROM agent_run_events WHERE run_id=%s AND sequence>%s ORDER BY sequence LIMIT 51
    """,
        (run_id, after),
    ).fetchall()
    return {"rows": rows[:50], "more": len(rows) > 50}


app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
app.state.remote_password = None


def allowed_host(host, remote):
    match = re.fullmatch(r"(localhost|[0-9.]+)(?::[0-9]{1,5})?", host)
    if not match:
        return False
    address = match.group(1)
    if address in ("localhost", "127.0.0.1"):
        return True
    if remote:
        try:
            IPv4Address(address)
            return True
        except ValueError:
            return False
    return False


@app.middleware("http")
async def check_access(request: Request, call_next):
    host = request.headers.get("host", "")
    origin = request.headers.get("origin")
    password = app.state.remote_password
    if (
        not allowed_host(host, bool(password))
        or (origin and origin != "http://" + host)
        or (
            request.url.path.startswith("/api/")
            and request.headers.get("x-inspector") != "1"
        )
    ):
        return JSONResponse({"detail": "不允许该来源访问。"}, status_code=403)
    if password:
        scheme, _, token = request.headers.get("authorization", "").partition(" ")
        expected = base64.b64encode(f"inspector:{password}".encode())
        if scheme.lower() != "basic" or not secrets.compare_digest(
            token.encode(), expected
        ):
            return JSONResponse(
                {"detail": "请使用诊断台账号登录。"},
                status_code=401,
                headers={
                    "WWW-Authenticate": 'Basic realm="Inspector", charset="UTF-8"'
                },
            )
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; style-src 'self' 'unsafe-inline'; "
        "frame-ancestors 'none'; object-src 'none'; base-uri 'none'"
    )
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@app.exception_handler(RequestValidationError)
async def invalid_request(request, exc):
    return JSONResponse({"detail": "请检查环境和查询条件。"}, status_code=422)


@app.get("/")
def index():
    return FileResponse(HERE / "static" / "index.html")


@app.get("/api/config")
def config():
    available = []
    for env in ("default", "dev", "test", "prod"):
        try:
            environment(env)
        except HTTPException:
            continue
        available.append(env)
    return {"available": available}


@app.post("/api/runs")
def runs(q: Recent):
    with connection(environment(q.env)) as conn:
        return recent(conn, q)


@app.post("/api/inspect")
def inspect(q: Inspect):
    with connection(environment(q.env)) as conn:
        return inspect_run(conn, q.run_id)


@app.post("/api/stats")
def stats(q: Stats):
    if q.start > q.end:
        raise HTTPException(422, "开始日期不能晚于结束日期。")
    with connection(environment(q.env)) as conn:
        return conversation_stats(conn, q)


@app.post("/api/events")
def events(q: Events):
    with connection(environment(q.env)) as conn:
        return stream_events(conn, q.run_id, q.after)


def optional_rows(conn, sql, params, warnings):
    try:
        with conn.transaction():
            return conn.execute(sql, params).fetchall()
    except psycopg.Error as exc:
        warnings.append(sql_error(exc))
        return []


@app.post("/api/detail")
def detail(q: Detail):
    with connection(environment(q.env)) as conn:
        record = conn.execute(
            """
            SELECT id, event_name, status, request_id, created_at, duration_ms,
                   input_summary, output_summary, error
            FROM agent_event_logs WHERE run_id=%s AND id=%s
            """,
            (q.run_id, q.event_id),
        ).fetchone()
        if not record:
            raise HTTPException(404, "当前运行中没有这条记录。")
        messages, warnings = [], []
        if record["event_name"] == "model.call":
            messages = optional_rows(
                conn,
                """
                SELECT role, left(content::text, 16000) AS payload,
                       length(content::text)>16000 AS truncated
                FROM agent_messages WHERE run_id=%s AND role IN ('user','assistant')
                ORDER BY sequence, id LIMIT 10
            """,
                (q.run_id,),
                warnings,
            )
        return {"record": record, "messages": messages, "warnings": warnings}


@app.post("/api/call")
def call(q: Call):
    # A tool_call_id may appear more than once. Do not pair by position.
    warnings = []
    params = (q.run_id, q.call_id)
    with connection(environment(q.env)) as conn:
        rows = optional_rows(
            conn,
            """
            SELECT sequence,created_at,event,left(data::text,32000) AS payload,
                   length(data::text)>32000 AS truncated
            FROM agent_run_events
            WHERE run_id=%s AND data->>'tool_call_id'=%s
              AND event IN ('tool.call.started','tool.call.completed','tool.call.failed')
            ORDER BY sequence LIMIT 51
        """,
            params,
            warnings,
        )
        source = "agent_run_events"
        if not rows:
            source = "agent_messages"
            rows = optional_rows(
                conn,
                """
                SELECT id AS sequence,created_at,
                       CASE WHEN role='tool_call' THEN 'tool.call.started'
                            WHEN content#>>'{0,status}'='error' THEN 'tool.call.failed'
                            ELSE 'tool.call.completed' END AS event,
                       left((content->0)::text,32000) AS payload,
                       length((content->0)::text)>32000 AS truncated
                FROM agent_messages WHERE run_id=%s AND content#>>'{0,tool_call_id}'=%s
                  AND role IN ('tool_call','tool_callback')
                ORDER BY sequence,message_order,id LIMIT 51
            """,
                params,
                warnings,
            )
        timings = optional_rows(
            conn,
            """
            SELECT id,status,duration_ms,input_summary->>'tool_run_id' AS tool_run_id,
                   input_summary->>'started_at' AS started_at, input_summary->>'ended_at' AS ended_at
            FROM agent_event_logs
            WHERE run_id=%s AND event_name='tool.execution'
              AND input_summary->>'tool_call_id'=%s AND input_summary->>'task_id' IS NULL
              AND coalesce(input_summary->>'agent','main')='main'
            ORDER BY id LIMIT 51
        """,
            params,
            warnings,
        )
    return {
        "events": rows[:50],
        "timings": timings[:50],
        "source": source,
        "warnings": warnings,
        "more": len(rows) > 50 or len(timings) > 50,
    }


app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
