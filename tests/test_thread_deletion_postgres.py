"""Opt-in deletion checks; all writes are confined to a disposable schema."""

from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from fastapi import HTTPException
from langgraph.checkpoint.postgres import PostgresSaver
from psycopg import sql
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from app.business_store import BusinessStore
from app.config import get_settings
from app.run_guard import RunGuard


TABLES = ('agent_threads', 'agent_messages', 'agent_runs', 'agent_subtasks', 'agent_video_jobs',
          'agent_session_runs', 'agent_session_sandboxes')
CHECKPOINTS = ('checkpoints', 'checkpoint_blobs', 'checkpoint_writes')


@pytest.fixture
def database(request):
    if not request.config.getoption('--thread-postgres'):
        pytest.skip('Use --thread-postgres to test deletion in an isolated schema')
    store = BusinessStore(get_settings())
    schema = f'thread_delete_test_{uuid4().hex}'
    uri = store.database_uri()
    with psycopg.connect(uri, autocommit=True, connect_timeout=5) as admin:
        admin.execute(sql.SQL('CREATE SCHEMA {}').format(sql.Identifier(schema)))
        try:
            with ConnectionPool(uri, min_size=1, max_size=4, kwargs={
                'row_factory': dict_row, 'options': f'-csearch_path={schema}', 'connect_timeout': 5,
            }) as pool:
                store.pool = pool
                store.setup()

                def connect():
                    return psycopg.connect(uri, autocommit=True, row_factory=dict_row,
                        options=f'-csearch_path={schema}', connect_timeout=5)

                yield SimpleNamespace(store=store, connect=connect)
        finally:
            admin.execute(sql.SQL('DROP SCHEMA {} CASCADE').format(sql.Identifier(schema)))


def seed(database, owner='alice', thread='chat_%_a', *, checkpoints=False):
    with database.connect() as conn:
        conn.execute('''INSERT INTO agent_threads(user_id,thread_id,checkpoint_thread_id,context_version)
            VALUES (%s,%s,%s,2)''', (owner, thread, f'{owner}:{thread}:v2'))
        run_id = f'run_{uuid4().hex}'
        conn.execute("INSERT INTO agent_runs(run_id,user_id,thread_id,status) VALUES (%s,%s,%s,'completed')",
                     (run_id, owner, thread))
        conn.execute('''INSERT INTO agent_messages(message_id,run_id,user_id,thread_id,sequence,role,content)
            VALUES (%s,%s,%s,%s,1,'user','[{"type":"text","text":"private"}]')''',
            (f'msg_{uuid4().hex}', run_id, owner, thread))
        conn.execute("INSERT INTO agent_run_events(run_id,sequence,event,data) VALUES (%s,1,'run.completed','{}')", (run_id,))
        conn.execute('''INSERT INTO agent_subtasks(task_id,user_id,thread_id,context_version,agent_name,instructions,status)
            VALUES (%s,%s,%s,2,'researcher','test','completed')''', (f'sub_{uuid4().hex}', owner, thread))
        conn.execute('''INSERT INTO agent_video_jobs(task_id,user_id,thread_id,kind,base_url,status)
            VALUES (%s,%s,%s,'image','http://video.invalid','completed')''', (f'video_{uuid4().hex}', owner, thread))
        conn.execute('INSERT INTO agent_session_runs(user_id,thread_id,run_id) VALUES (%s,%s,%s)', (owner, thread, run_id))
        conn.execute('''INSERT INTO agent_session_sandboxes(user_id,thread_id,storage_key,template,domain)
            VALUES (%s,%s,'test-storage','test-template','test.invalid')''', (owner, thread))
        if checkpoints:
            for version in (1, 2):
                checkpoint_thread = f'{owner}:{thread}:v{version}'
                conn.execute("INSERT INTO checkpoints(thread_id,checkpoint_id,checkpoint) VALUES (%s,'cp','{}')", (checkpoint_thread,))
                conn.execute("""INSERT INTO checkpoint_blobs(thread_id,channel,version,type,blob)
                    VALUES (%s,'messages','1','json',%s)""", (checkpoint_thread, b'{}'))
                conn.execute("""INSERT INTO checkpoint_writes(thread_id,checkpoint_id,task_id,idx,channel,type,blob)
                    VALUES (%s,'cp','task',0,'messages','json',%s)""", (checkpoint_thread, b'{}'))
    return run_id


@pytest.mark.parametrize('checkpoints', [False, True], ids=['echo', 'deepagents'])
def test_deletes_owned_data_all_versions_and_preserves_other_conversations(database, checkpoints):
    if checkpoints:
        with database.connect() as conn:
            PostgresSaver(conn).setup()
    target_run = seed(database, checkpoints=checkpoints)
    other_run = seed(database, 'bob', checkpoints=checkpoints)
    prefix_run = seed(database, thread='chat_%_a:v2', checkpoints=checkpoints)
    assert database.store.delete_thread('not-owner', 'chat_%_a') is False
    assert database.store.delete_thread('alice', 'chat_%_a') is True
    assert database.store.delete_thread('alice', 'chat_%_a') is False
    with database.connect() as conn:
        for table in TABLES:
            assert conn.execute(sql.SQL('SELECT count(*) AS n FROM {} WHERE user_id=%s AND thread_id=%s').format(
                sql.Identifier(table)), ('alice', 'chat_%_a')).fetchone()['n'] == 0
            assert conn.execute(sql.SQL('SELECT count(*) AS n FROM {} WHERE user_id=%s AND thread_id=%s').format(
                sql.Identifier(table)), ('bob', 'chat_%_a')).fetchone()['n'] == 1
            assert conn.execute(sql.SQL('SELECT count(*) AS n FROM {} WHERE user_id=%s AND thread_id=%s').format(
                sql.Identifier(table)), ('alice', 'chat_%_a:v2')).fetchone()['n'] == 1
        assert conn.execute('SELECT 1 FROM agent_run_events WHERE run_id=%s', (target_run,)).fetchone() is None
        for other in (other_run, prefix_run):
            assert conn.execute('SELECT 1 FROM agent_run_events WHERE run_id=%s', (other,)).fetchone()
        if checkpoints:
            for table in CHECKPOINTS:
                rows = conn.execute(sql.SQL('SELECT DISTINCT thread_id FROM {}').format(sql.Identifier(table))).fetchall()
                assert {row['thread_id'] for row in rows} == {
                    'bob:chat_%_a:v1', 'bob:chat_%_a:v2', 'alice:chat_%_a:v2:v1', 'alice:chat_%_a:v2:v2'}


def test_live_run_blocks_deletion_and_deleted_thread_cannot_start_again(database):
    seed(database)
    guard = RunGuard(database.store, 'alice', 'chat_%_a', connect=database.connect).open()
    try:
        with pytest.raises(HTTPException) as error:
            database.store.delete_thread('alice', 'chat_%_a')
        assert error.value.status_code == 409
        assert database.store.get_thread('alice', 'chat_%_a') is not None
        guard.check()
    finally:
        guard.close()
    assert database.store.delete_thread('alice', 'chat_%_a') is True
    late = RunGuard(database.store, 'alice', 'chat_%_a', connect=database.connect)
    with pytest.raises(HTTPException) as error:
        late.open()
    assert error.value.status_code == 404
    assert late.conn is None


@pytest.mark.parametrize('status', ['pending', 'running', 'cancelling'])
def test_active_child_prevents_partial_deletion(database, status):
    seed(database)
    with database.connect() as conn:
        conn.execute('UPDATE agent_subtasks SET status=%s', (status,))
    with pytest.raises(HTTPException) as error:
        database.store.delete_thread('alice', 'chat_%_a')
    assert error.value.status_code == 409
    assert database.store.get_thread('alice', 'chat_%_a') is not None
    with database.connect() as conn:
        assert conn.execute('SELECT count(*) AS n FROM agent_messages').fetchone()['n'] == 1
        conn.execute("UPDATE agent_subtasks SET status='completed'")
    assert database.store.delete_thread('alice', 'chat_%_a') is True


def test_failed_deletion_rolls_back_messages_and_checkpoints(database):
    with database.connect() as conn:
        PostgresSaver(conn).setup()
    seed(database, checkpoints=True)
    with database.connect() as conn:
        conn.execute("""CREATE FUNCTION reject_delete() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN RAISE EXCEPTION 'intentional test rollback'; END; $$""")
        conn.execute('CREATE TRIGGER reject_delete BEFORE DELETE ON agent_runs FOR EACH ROW EXECUTE FUNCTION reject_delete()')
    with pytest.raises(psycopg.errors.RaiseException, match='intentional test rollback'):
        database.store.delete_thread('alice', 'chat_%_a')
    with database.connect() as conn:
        for table in TABLES:
            assert conn.execute(sql.SQL('SELECT count(*) AS n FROM {}').format(sql.Identifier(table))).fetchone()['n'] == 1
        for table in CHECKPOINTS:
            assert conn.execute(sql.SQL('SELECT count(*) AS n FROM {}').format(sql.Identifier(table))).fetchone()['n'] == 2


def test_concurrent_checkpoint_startup_and_routing(database, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    from langgraph.checkpoint.base import empty_checkpoint
    from psycopg.conninfo import make_conninfo

    from app.runtime import AgentRuntime

    with database.store.connection() as conn:
        schema = conn.execute("SELECT current_schema() AS name").fetchone()["name"]
    uri = make_conninfo(database.store.database_uri(), options=f"-csearch_path={schema}")
    monkeypatch.setattr(AgentRuntime, "build_database_uri", lambda self: uri)
    settings = SimpleNamespace(sandbox_enabled=False, agent_backend="deepagents",
                       checkpoint_pool_min=1, checkpoint_pool_max=4, checkpoint_savers=4)
    workers = [AgentRuntime(settings) for _ in range(4)]
    try:
        with ThreadPoolExecutor(max_workers=4) as executor:
            list(executor.map(lambda runtime: runtime.start(), workers))
            saver = workers[0].checkpointer
            reader = workers[1].checkpointer
            assert len({id(s.lock) for s in saver.savers}) == 4
            assert all(s.conn is workers[0]._checkpointer_pool for s in saver.savers)

            def round_trip(i):
                config = workers[0].config("alice", str(i))
                config["configurable"]["checkpoint_ns"] = ""
                target = saver._saver(config)
                assert saver.savers.index(target) == reader.savers.index(reader._saver(config))
                checkpoint = empty_checkpoint()
                saved = saver.put(config, checkpoint, {}, {})
                saver.put_writes(saved, [("answer", i)], "task")
                assert reader.get_tuple(config).pending_writes == [("task", "answer", i)]
                assert next(reader.list(config)).checkpoint["id"] == checkpoint["id"]
                reader.delete_thread(config["configurable"]["thread_id"])
                assert saver.get_tuple(config) is None
                return id(target)

            assert len(set(executor.map(round_trip, range(8)))) > 1
    finally:
        for runtime in workers:
            runtime.stop()
