import sys
from pathlib import Path
import pytest


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def pytest_addoption(parser):
    parser.addoption("--thread-postgres", action="store_true", default=False,
                     help="Test thread deletion in an isolated PostgreSQL schema.")
    parser.addoption("--video-postgres", action="store_true", default=False,
                     help="Verify durable video jobs in an isolated PostgreSQL schema.")
    parser.addoption("--run-postgres", action="store_true", default=False,
                     help="Test background runs and event replay in an isolated PostgreSQL schema.")
    parser.addoption("--sandbox-postgres", action="store_true", default=False,
                     help="Test sandbox mapping and Run locks in an isolated PostgreSQL schema.")
    parser.addoption(
        "--subagent-postgres", action="store_true", default=False,
        help="Test the subagent queue in an isolated PostgreSQL schema.",
    )
    parser.addoption(
        "--agent-postgres", action="store_true", default=False,
        help="Test legacy DeepAgents checkpoints in an isolated PostgreSQL schema.",
    )
    parser.addoption(
        "--auth-postgres", action="store_true", default=False,
        help="Test auth SQL against the configured PostgreSQL using an isolated temporary schema.",
    )


@pytest.fixture(autouse=True)
def prevent_unit_tests_using_application_database(request, monkeypatch):
    integration_flags = {
        "test_thread_deletion_postgres.py": "--thread-postgres",
        "test_video_jobs_postgres.py": "--video-postgres",
        "test_background_runs_postgres.py": "--run-postgres",
        "test_run_inspector_postgres.py": "--run-postgres",
        "test_sandbox_postgres.py": "--sandbox-postgres",
        "test_deepagents_migration.py": "--agent-postgres",
        "test_auth_postgres.py": "--auth-postgres",
        "test_subagents_postgres.py": "--subagent-postgres",
    }
    flag = integration_flags.get(request.node.path.name)
    if flag and request.config.getoption(flag):
        return
    from app.business_store import business_store
    from app.config import Settings
    import psycopg

    # Even an accidentally failed assertion must not print real connection
    # credentials in pytest's argument/traceback rendering.
    monkeypatch.setattr(Settings, "pg_password", "unit-test-only")
    monkeypatch.setattr(Settings, "pg_host", "unit-test.invalid")
    monkeypatch.setattr(Settings, "pg_user", "unit-test")

    def blocked(*args, **kwargs):
        raise AssertionError("Unit tests must mock database access; opt-in integration tests use temporary schemas")

    monkeypatch.setattr(business_store, "start", blocked)
    monkeypatch.setattr(psycopg, "connect", blocked)
