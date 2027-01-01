"""Generate the offline example from synthetic rows in temporary tables only.

Run explicitly from the repository root with python scripts/run_inspector/sample.py.
No production schema or application modules are needed.
"""

import json
from datetime import datetime, timedelta

import psycopg
from fastapi.encoders import jsonable_encoder
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

if __package__:
    from .server import HERE, environment, inspect_run, stream_events
else:
    from server import HERE, environment, inspect_run, stream_events

RUN = "run_6b91dd10472f4da49570b632c8d29031"
START = datetime.fromisoformat("2026-12-30T14:32:08+08:00")


def at(seconds):
    return START + timedelta(seconds=seconds)


def seed(conn):
    conn.execute("SET LOCAL search_path TO pg_temp")
    conn.execute("SET LOCAL TIME ZONE 'Asia/Shanghai'")
    conn.execute("""
        CREATE TEMP TABLE agent_runs (run_id text,user_id text,thread_id text,status text,created_at timestamptz,
          completed_at timestamptz,usage jsonb,error jsonb,budget_tools int,budget_tokens int);
        CREATE TEMP TABLE agent_messages (id serial,run_id text,user_id text,thread_id text,
          sequence int,message_order int DEFAULT 0,role text,content jsonb);
        CREATE TEMP TABLE agent_event_logs (id serial,run_id text,event_type text,event_name text,status text,
          created_at timestamptz,duration_ms int,input_summary jsonb,output_summary jsonb,error jsonb,request_id text);
        CREATE TEMP TABLE agent_subtasks (parent_run_id text,task_id text,agent_name text,status text,
          created_at timestamptz,started_at timestamptz,completed_at timestamptz,monitor jsonb,tool_call_id text,error text);
        CREATE TEMP TABLE agent_run_events (run_id text,sequence serial,event text,data jsonb,created_at timestamptz);
        CREATE TEMP TABLE api_request_logs (run_id text,started_at timestamptz,completed_at timestamptz,
          duration_ms int,request_id text,status_code int,route text,path text,status text,error jsonb);
    """)
    conn.execute(
        "INSERT INTO agent_runs VALUES (%s,'demo','thread_story_review','completed',%s,%s,%s,NULL,14,38124)",
        (RUN, at(0), at(96.4), Jsonb({"total_tokens": 23905})),
    )
    for sequence, run_id, prompt in [
        (1, "previous", "短剧大纲评估"),
        (2, RUN, "请检查大纲中的人物动机和节奏，整理一份评估报告。"),
    ]:
        conn.execute(
            """INSERT INTO agent_messages(run_id,user_id,thread_id,sequence,role,content)
               VALUES (%s,'demo','thread_story_review',%s,'user',%s)""",
            (run_id, sequence, Jsonb([{"type": "text", "text": prompt}])),
        )

    def event(t, name, **data):
        conn.execute(
            "INSERT INTO agent_run_events(run_id,event,data,created_at) VALUES (%s,%s,%s,%s)",
            (RUN, name, Jsonb(data), at(t)),
        )

    def log(
        name, a, b, kind="stage", actor=None, status="completed", output=None, **inputs
    ):
        inputs.update(
            started_at=at(a).isoformat(),
            ended_at=at(b).isoformat(),
            agent="subagent" if actor else "main",
        )
        if actor:
            inputs["task_id"] = actor
        conn.execute(
            """INSERT INTO agent_event_logs(run_id,event_type,event_name,status,created_at,duration_ms,
                     input_summary,output_summary) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
            (
                RUN,
                kind,
                name,
                status,
                at(b),
                round((b - a) * 1000),
                Jsonb(inputs),
                Jsonb(output or {}),
            ),
        )

    def model(a, b, actor=None, retry=None, failed=False):
        out = (
            {"http_status": 503, "upstream_error": "模型服务暂时不可用，已安排重试"}
            if failed
            else {"first_chunk_ms": 670}
        )
        if retry:
            out["retry_wait_ms"] = 2000
        log(
            "model.call",
            a,
            b,
            "model",
            actor,
            "failed" if failed else "completed",
            out,
            model_call_id=f"model_{a}",
            retry_of=retry,
            timing_source="http_request",
        )

    def tool(a, b, name, actor=None, command=None):
        cid = f"call_{a}"
        log(
            "tool.execution",
            a,
            b,
            "tool",
            actor,
            tool_name=name,
            tool_call_id=cid,
            tool_run_id=f"tool_{a}",
        )
        if actor:
            return
        args = (
            {"command": command} if command else {"file_path": "/workspace/outline.md"}
        )
        event(a, "tool.call.started", tool_call_id=cid, tool_type=name, arguments=args)
        event(
            b,
            "tool.call.completed",
            tool_call_id=cid,
            tool_type=name,
            result="校验通过" if command else "ok",
        )

    event(0, "run.started", run_id=RUN)
    log("attachments.import", 0, 2)
    model(2, 12)
    tool(12, 15, "read_file")
    model(15, 20)
    for i, (name, a, b) in enumerate(
        [("researcher", 21, 48), ("general-purpose", 24, 59), ("reviewer", 31, 53)]
    ):
        child = f"sub_{i + 1:02}"
        log(
            "tool.execution",
            20,
            b + 0.5,
            "tool",
            tool_name="task",
            tool_call_id=f"task_{i}",
            tool_run_id=f"delegate_{i}",
        )
        event(
            20,
            "tool.call.started",
            tool_call_id=f"task_{i}",
            tool_type="task",
            arguments={"subagent_type": name},
        )
        conn.execute(
            "INSERT INTO agent_subtasks VALUES (%s,%s,%s,'completed',%s,%s,%s,%s,%s,'')",
            (
                RUN,
                child,
                name,
                at(20),
                at(a),
                at(b),
                Jsonb({"phase": "done", "model_calls": 2, "tool_calls": 1}),
                f"task_{i}",
            ),
        )
        if not i:
            model(a, 27, child, failed=True)
            model(29, 36, child, retry="model_21")
        else:
            model(a, a + 10, child)
        tool(b - 11, b - 7, "read_file" if i != 1 else "write_file", child)
        model(b - 7, b, child)
    for i, b in [(0, 48), (2, 53), (1, 59)]:
        event(
            b + 0.5,
            "tool.call.completed",
            tool_call_id=f"task_{i}",
            tool_type="task",
            result={"status": "completed"},
        )
    model(60, 66)
    for a in (66, 70, 74):
        tool(
            a,
            a + 3,
            "execute",
            command="python /workspace/validate.py --input outline.md",
        )
        if a != 74:
            model(a + 3, a + 4)
    model(77, 93)
    tool(93, 95, "publish_sandbox_files")
    log("sandbox.sync", 95, 96.3)
    event(96, "message.delta", text="评估完成，报告已发布。")
    event(96.4, "run.completed", status="completed")


if __name__ == "__main__":
    db = environment()
    if db.host not in ("127.0.0.1", "localhost", "::1"):
        raise SystemExit("示例仅使用本机临时表。")
    with psycopg.connect(
        host=db.host,
        port=db.port,
        dbname=db.database,
        user=db.user,
        password=db.password.get_secret_value(),
        row_factory=dict_row,
    ) as conn:
        seed(conn)
        result = inspect_run(conn, RUN)
        assert not result["warnings"], result["warnings"]
        assert len(result["repeat"]) == 3
        assert max(t["连续相同次数"] or 0 for t in result["tools"]) == 3
        result["events"] = stream_events(conn, RUN, 0)
        conn.rollback()
    (HERE / "static" / "sample.json").write_text(
        json.dumps(jsonable_encoder(result), ensure_ascii=False, indent=2) + "\n",
        encoding="utf8",
    )
