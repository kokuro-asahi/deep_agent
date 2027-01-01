"""Opt-in inspector checks using only temporary tables."""

import psycopg
import pytest
from psycopg.rows import dict_row

from app.config import get_settings
from scripts.run_inspector import sample, server


@pytest.fixture
def inspector_db(request):
    if not request.config.getoption("--run-postgres"):
        pytest.skip("Use --run-postgres for inspector SQL checks")
    settings = get_settings()
    with psycopg.connect(
        host=settings.pg_host,
        port=settings.pg_port,
        dbname=settings.pg_database,
        user=settings.pg_user,
        password=settings.pg_password,
        row_factory=dict_row,
        connect_timeout=5,
    ) as conn:
        sample.seed(conn)
        yield conn
        conn.rollback()


def test_prompt_lookup_by_owner_thread_and_run(inspector_db):
    conn = inspector_db
    conn.execute("""
        INSERT INTO agent_messages(run_id,user_id,thread_id,sequence,role,content)
        VALUES ('other','else','thread_story_review',0,'user','[{"type":"text","text":"wrong user"}]'),
               ('other','demo','other',0,'user','[{"type":"text","text":"wrong thread"}]');
        UPDATE agent_messages SET content='[{"type":"file","url":"secret"},
            {"type":"text","text":"第一段"},{"type":"image","url":"secret"},
            {"type":"text","text":"第二段"}]' WHERE sequence=2;
    """)
    run = server.recent(conn, server.Recent())["runs"][0]
    assert run["session_title"] == "短剧大纲评估"
    assert run["user_input"] == "第一段\n第二段"
    detail = server.inspect_run(conn, sample.RUN)["run"]
    assert detail["session_title"] == run["session_title"]
    assert detail["user_input"] == run["user_input"]
    conn.execute("""
        UPDATE agent_messages
        SET content=jsonb_build_array(jsonb_build_object('type','text','text',repeat('长',301)))
        WHERE sequence=2
    """)
    preview = server.recent(conn, server.Recent())["runs"][0]
    assert preview["input_truncated"] and len(preview["user_input"]) == 300
    assert len(server.inspect_run(conn, sample.RUN)["run"]["user_input"]) == 301
    conn.execute("UPDATE agent_messages SET content='[]' WHERE sequence=2")
    assert server.recent(conn, server.Recent())["runs"][0]["user_input"] is None
    conn.execute("""
        CREATE TEMP TABLE agent_threads (user_id text, thread_id text, agent_role text);
        INSERT INTO agent_threads VALUES ('demo','thread_story_review','director');
        UPDATE agent_messages SET content='[]' WHERE sequence=1
    """)
    assert server.recent(conn, server.Recent())["runs"][0]["session_title"] == "director"


def test_title_skips_file_only_opening_and_blank_text(inspector_db):
    conn = inspector_db
    conn.execute("""
        UPDATE agent_messages SET content='[{"type":"file","url":"secret"}]' WHERE sequence=1;
        UPDATE agent_messages SET content='[{"type":"text","text":"  "},
            {"type":"text","text":"第一句"},{"type":"text","text":"第二句"}]' WHERE sequence=2;
        INSERT INTO agent_runs(run_id, user_id, thread_id, status, created_at)
        VALUES ('previous','demo','thread_story_review','completed',now());
    """)
    result = server.recent(conn, server.Recent())
    assert not result["warnings"]
    runs = {r["run_id"]: r for r in result["runs"]}
    assert runs["previous"]["session_title"] == runs[sample.RUN]["session_title"] == "第一句"
    assert runs["previous"]["user_input"] is None
    assert server.inspect_run(conn, sample.RUN)["run"]["session_title"] == "第一句"


def test_stats_calendar_boundaries_and_statuses(inspector_db):
    conn = inspector_db
    conn.execute("""
        INSERT INTO agent_runs(run_id,user_id,thread_id,status,created_at) VALUES
        ('a','alice','t','completed','2026-11-29 15:59:59+00'),
        ('b','alice','t','failed','2026-11-29 16:00:00+00'),
        ('c','alice','t','completed','2026-11-30 16:00:00+00'),
        ('d','alice','t','failed','2026-12-01 16:00:00+00'),
        ('e','alice','t','running','2026-12-01 08:00:00+00'),
        ('f','alice','t','cancelled','2026-12-01 08:00:00+00'),
        ('g','bob','t','failed','2026-12-01 08:00:00+00')
    """)

    def rows(period):
        q = server.Stats(
            start="2026-11-29", end="2026-12-01", user_id=" alice ", period=period
        )
        return [
            (str(r["period"]), r["success"], r["failed"])
            for r in server.conversation_stats(conn, q)["rows"]
        ]

    assert rows("day") == [
        ("2026-12-01", 1, 0),
        ("2026-11-30", 0, 1),
        ("2026-11-29", 1, 0),
    ]
    assert rows("week") == [("2026-11-30", 1, 1), ("2026-11-23", 1, 0)]
    assert rows("month") == [("2026-12-01", 1, 0), ("2026-11-01", 1, 1)]
