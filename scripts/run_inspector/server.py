"""Read-only run inspector, independent of app.main and its startup hooks."""

import base64
import os
import re
import secrets
import tempfile
from contextlib import contextmanager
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
    db: Database | None = None


class Recent(Query):
    search: str = Field(default="", max_length=200)
    status: str = Field(default="", max_length=32)
    offset: int = Field(default=0, ge=0, le=1000000)
    save: bool = False


class Inspect(Query):
    run_id: str = Field(min_length=1, max_length=200)


class Call(Inspect):
    call_id: str = Field(min_length=1, max_length=512)


class Events(Inspect):
    after: int = Field(default=0, ge=0, le=2**63 - 1)


def environment():
    # Pick a complete file. Never combine credentials from different databases.
    path = LOCAL_ENV if LOCAL_ENV.exists() else ROOT_ENV
    values = dotenv_values(path, interpolate=False) if path.exists() else {}

    def read(name, default=""):
        key = "PG_" + name.upper()
        return (
            values.get(key, os.getenv(key, default))
            if path == ROOT_ENV
            else values.get(key, default)
        )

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
        raise HTTPException(
            422, "服务端 .env 缺少有效的 PG_* 配置，请切换到手动连接。"
        ) from None


def save_environment(db):
    values = {**db.model_dump(), "password": db.password.get_secret_value()}
    with tempfile.NamedTemporaryFile(
        mode="w", prefix=".env.", dir=LOCAL_ENV.parent, encoding="utf8", delete=False
    ) as f:
        temp = Path(f.name)
        try:
            for k, v in values.items():
                # dotenv single-quoted strings support escaped backslash and single quote.
                value = str(v).replace("\\", "\\\\").replace("'", "\\'")
                f.write(f"PG_{k.upper()}='{value}'\n")
            f.close()
            temp.replace(LOCAL_ENV)
        finally:
            temp.unlink(missing_ok=True)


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


def recent(conn, q):
    term = q.search.strip()
    rows = conn.execute(
        f"""
        SELECT {RUN_COLUMNS} FROM agent_runs
        WHERE (%s='' OR status=%s)
          AND (%s='' OR strpos(lower(run_id),lower(%s))>0 OR strpos(lower(thread_id),lower(%s))>0
                     OR strpos(lower(user_id),lower(%s))>0)
        ORDER BY created_at DESC,run_id DESC LIMIT 31 OFFSET %s
    """,
        (q.status, q.status, term, term, term, term, q.offset),
    ).fetchall()
    return {"runs": rows[:30], "more": len(rows) > 30}


def inspect_run(conn, run_id):
    run = conn.execute(
        f"""SELECT {RUN_COLUMNS},usage,error FROM agent_runs WHERE run_id=%s""",
        (run_id,),
    ).fetchone()
    if not run:
        raise HTTPException(404, "找不到该运行记录。")
    result = {"run": run, "warnings": {}, "truncated": []}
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
    return JSONResponse(
        {"detail": "请检查连接字段、端口、SSL 模式或查询条件。"}, status_code=422
    )


@app.get("/")
def index():
    return FileResponse(HERE / "static" / "index.html")


@app.get("/api/config")
def config():
    try:
        db = environment().model_dump(exclude={"password"})
    except HTTPException:
        db = None
    return {
        "config": db,
        "source": "scripts/run_inspector/.env"
        if LOCAL_ENV.exists()
        else "项目 .env / 环境变量",
    }


@app.post("/api/runs")
def runs(q: Recent):
    db = q.db or environment()
    with connection(db) as conn:
        result = recent(conn, q)
    if q.save and q.db:
        try:
            save_environment(db)
        except OSError:
            raise HTTPException(
                500, "连接成功，但无法保存本地配置，请检查目录写入权限。"
            ) from None
    return result


@app.post("/api/inspect")
def inspect(q: Inspect):
    with connection(q.db or environment()) as conn:
        return inspect_run(conn, q.run_id)


@app.post("/api/events")
def events(q: Events):
    with connection(q.db or environment()) as conn:
        return stream_events(conn, q.run_id, q.after)


@app.post("/api/call")
def call(q: Call):
    # Preserve every occurrence. A tool_call_id can be reused by the model.
    with connection(q.db or environment()) as conn:
        rows = conn.execute(
            """
            SELECT sequence,created_at,event,left(data::text,32000) AS payload,
                   length(data::text)>32000 AS truncated
            FROM agent_run_events
            WHERE run_id=%s AND data->>'tool_call_id'=%s
              AND event IN ('tool.call.started','tool.call.completed','tool.call.failed')
            ORDER BY sequence LIMIT 51
        """,
            (q.run_id, q.call_id),
        ).fetchall()
        timings = conn.execute(
            """
            SELECT id,status,duration_ms,input_summary->>'tool_run_id' AS tool_run_id,
                   input_summary->>'started_at' AS started_at, input_summary->>'ended_at' AS ended_at
            FROM agent_event_logs
            WHERE run_id=%s AND event_name='tool.execution'
              AND input_summary->>'tool_call_id'=%s AND input_summary->>'task_id' IS NULL
              AND coalesce(input_summary->>'agent','main')='main'
            ORDER BY id LIMIT 51
        """,
            (q.run_id, q.call_id),
        ).fetchall()
    return {
        "events": rows[:50],
        "timings": timings[:50],
        "more": len(rows) > 50 or len(timings) > 50,
    }


app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
