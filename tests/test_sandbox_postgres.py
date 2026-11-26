from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import psycopg
import pytest
from fastapi import HTTPException
from psycopg import sql
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from app.business_store import BusinessStore
from app.config import get_settings
from app.run_guard import RunGuard
from app.sandbox.store import SandboxStore


def test_mapping_atomic_run_admission_and_crash_recovery(request):
    if not request.config.getoption("--sandbox-postgres"):
        pytest.skip("Use --sandbox-postgres for isolated database integration")
    business = BusinessStore(get_settings())
    schema = f"sandbox_test_{uuid4().hex}"
    with psycopg.connect(business.database_uri(), autocommit=True, connect_timeout=5) as admin:
        admin.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        try:
            options = {"options": f"-csearch_path={schema}", "row_factory": dict_row, "connect_timeout": 5}
            with ConnectionPool(business.database_uri(), min_size=1, max_size=4, kwargs=options) as pool:
                business.pool = pool
                business.setup()
                business.setup()
                thread = business.get_or_create_thread("alice", None, "director", None, [])
                thread_id = thread["thread_id"]
                connect = lambda: psycopg.connect(business.database_uri(), autocommit=True, **options)

                def acquire():
                    guard = RunGuard(business, "alice", thread_id, connect=connect)
                    try:
                        return guard.open()
                    except HTTPException as exc:
                        return exc.status_code

                with ThreadPoolExecutor(max_workers=2) as executor:
                    results = list(executor.map(lambda _: acquire(), range(2)))
                assert sum(isinstance(item, RunGuard) for item in results) == 1
                assert 409 in results
                owner = next(item for item in results if isinstance(item, RunGuard))
                owner.check()
                store = SandboxStore(business)
                store.bind(owner.scope, "sandbox-a", "cos-session", "template", "domain")
                store.renewed(owner.scope, "sandbox-a", 3600)
                record = store.get("alice", thread_id)
                assert record["status"] == "running"
                assert record["sandbox_id"] == "sandbox-a"
                assert store.get("bob", thread_id) is None
                store.state(owner.scope, "sandbox-a", "absent")
                store.bind(owner.scope, "sandbox-b", "cos-session", "template", "domain")
                assert store.get("alice", thread_id)["storage_key"] == "cos-session"
                # Simulate a crashed owner: PostgreSQL releases its advisory
                # lock, while the durable ownership record remains.
                owner.conn.close()
                next_owner = acquire()
                try:
                    assert next_owner.interrupted_run_id == owner.run_id
                    next_owner.check()
                finally:
                    next_owner.close()
                    owner.close(False)
                final = acquire()
                assert final.interrupted_run_id is None
                final.close()
        finally:
            admin.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))
