"""Durable output for background runs, shared by all API workers."""

from psycopg.types.json import Jsonb

from app.business_store import business_store
from app.file_links import downloads, repair_links, repaired_deltas


def setup_run_events(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS agent_run_events (
            run_id TEXT NOT NULL REFERENCES agent_runs(run_id) ON DELETE CASCADE,
            sequence BIGINT NOT NULL,
            event TEXT NOT NULL,
            data JSONB NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (run_id, sequence)
        )
    """)


class RunEventStore:
    def connection(self):
        return business_store.connection()

    def get_run(self, user_id, run_id):
        with self.connection() as conn:
            return conn.execute("""
                SELECT run_id, user_id, thread_id, status, message, usage, error, created_at, completed_at
                FROM agent_runs WHERE user_id=%s AND run_id=%s
            """, (user_id, run_id)).fetchone()

    def repair_delivery(self, row, replay=False):
        """Read only the authenticated run's original artifacts for legacy links."""
        with self.connection() as conn:
            records = conn.execute("""
                SELECT content FROM agent_messages
                WHERE user_id=%s AND run_id=%s AND role='assistant'
            """, (row["user_id"], row["run_id"])).fetchall()
            files = downloads(block for record in records for block in record["content"])
            fixed = repair_links(row["message"], files)
            if not replay or fixed == row["message"]:
                return fixed, {}
            deltas = conn.execute("""
                SELECT sequence, event, data FROM agent_run_events
                WHERE run_id=%s AND event='message.delta' ORDER BY sequence
            """, (row["run_id"],)).fetchall()
            return fixed, repaired_deltas(deltas, files)

    def latest_run(self, user_id, thread_id):
        with self.connection() as conn:
            return conn.execute("""
                SELECT run_id, status FROM agent_runs WHERE user_id=%s AND thread_id=%s
                ORDER BY created_at DESC LIMIT 1
            """, (user_id, thread_id)).fetchone()

    def request_cancel(self, user_id, run_id):
        """The run row serializes completion, new delegation and cancellation."""
        with self.connection() as conn:
            row = conn.execute("""
                SELECT run_id, user_id, thread_id, status FROM agent_runs
                WHERE user_id=%s AND run_id=%s FOR UPDATE
            """, (user_id, run_id)).fetchone()
            if row and row["status"] in {"running", "cancelling"}:
                conn.execute("UPDATE agent_runs SET status='cancelling' WHERE run_id=%s", (run_id,))
                conn.execute("""
                    UPDATE agent_subtasks SET
                        status=CASE WHEN status='pending' THEN 'cancelled' ELSE 'cancelling' END,
                        progress=CASE WHEN status='pending' THEN '已取消' ELSE '正在停止' END,
                        completed_at=CASE WHEN status='pending' THEN now() ELSE completed_at END,
                        updated_at=now()
                    WHERE user_id=%s AND parent_run_id=%s AND status IN ('pending','running')
                """, (user_id, run_id))
                row["status"] = "cancelling"
            conn.commit()
            return row

    def finish_cancel(self, user_id, run_id):
        with self.connection() as conn:
            conn.execute("""
                UPDATE agent_runs SET status='cancelled', error=NULL, completed_at=now()
                WHERE user_id=%s AND run_id=%s AND status='cancelling'
            """, (user_id, run_id))
            conn.commit()
        return self.get_run(user_id, run_id)

    def append(self, run_id, events):
        if not events:
            return
        with self.connection() as conn:
            with conn.cursor() as cursor:
                cursor.executemany("""
                    INSERT INTO agent_run_events(run_id, sequence, event, data) VALUES (%s,%s,%s,%s)
                    ON CONFLICT (run_id, sequence) DO NOTHING
                """, [(run_id, sequence, event, Jsonb(data)) for sequence, event, data in events])
            conn.commit()

    def read(self, user_id, run_id, after, limit=200):
        with self.connection() as conn:
            return conn.execute("""
                SELECT e.sequence, e.event, e.data FROM agent_run_events e
                JOIN agent_runs r ON r.run_id=e.run_id
                WHERE r.user_id=%s AND e.run_id=%s AND e.sequence>%s
                ORDER BY e.sequence LIMIT %s
            """, (user_id, run_id, after, limit)).fetchall()

    def recover_interrupted(self):
        # A live process owns a session advisory lock. Only mark abandoned
        # runs; starting another API worker must never stop a live run.
        import json

        with self.connection() as conn:
            rows = conn.execute("""
                SELECT run_id,user_id,thread_id FROM agent_runs WHERE status IN ('running','cancelling')
            """).fetchall()
        for row in rows:
            with self.connection() as conn:
                key = json.dumps([row["user_id"], row["thread_id"]], ensure_ascii=True)
                locked = conn.execute("SELECT pg_try_advisory_xact_lock(hashtextextended(%s,731420)) AS acquired",
                                      (key,)).fetchone()["acquired"]
                if locked:
                    conn.execute("""
                        UPDATE agent_runs SET status='failed', completed_at=now(),
                            error='{"code":"AGENT_RUN_FAILED","message":"服务进程中断，任务未完成","retryable":false}'::jsonb
                        WHERE run_id=%s AND status IN ('running','cancelling')
                    """, (row["run_id"],))
                conn.commit()


run_event_store = RunEventStore()
