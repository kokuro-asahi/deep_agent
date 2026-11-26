"""Read distinct summary events across a conversation's context versions."""

from collections.abc import Mapping

from fastapi import HTTPException
from langgraph.checkpoint.postgres import PostgresSaver
from psycopg.errors import UndefinedTable

from app.business_store import business_store
from app.errors import ErrorCode, error_info, raise_thread_not_found
from app.runtime import extract_text


# Only fetch summary blobs, never deserialize the conversation's entire message
# history. A summary channel version is shared by many later checkpoints; keep
# its first checkpoint so pagination and creation times remain stable.
SUMMARY_SQL = """
    WITH events AS (
        SELECT DISTINCT ON (versions.version,
                            c.checkpoint -> 'channel_versions' ->> '_summarization_event')
            versions.version AS context_version,
            c.thread_id, c.checkpoint_ns, c.checkpoint_id,
            c.checkpoint ->> 'ts' AS created_at,
            c.checkpoint -> 'channel_versions' ->> '_summarization_event' AS event_version,
            c.checkpoint -> 'channel_values' -> '_summarization_event' AS inline_event
        FROM generate_series(1, %s) AS versions(version)
        JOIN checkpoints c ON c.thread_id = %s || versions.version::text
        WHERE c.checkpoint_ns = ''
          AND c.checkpoint -> 'channel_versions' ? '_summarization_event'
          AND (%s::integer IS NULL OR versions.version = %s)
        ORDER BY versions.version,
                 c.checkpoint -> 'channel_versions' ->> '_summarization_event',
                 c.checkpoint_id ASC
    )
    SELECT e.*, b.type, b.blob
    FROM events e
    LEFT JOIN checkpoint_blobs b
      ON b.thread_id = e.thread_id AND b.checkpoint_ns = e.checkpoint_ns
     AND b.channel = '_summarization_event' AND b.version = e.event_version
    WHERE (%s::text IS NULL OR e.checkpoint_id < %s)
    ORDER BY e.checkpoint_id DESC
    LIMIT %s
"""


def list_memory_summaries(user_id: str, thread_id: str, *, context_version: int | None = None,
                          cursor: str | None = None, limit: int = 20) -> dict:
    thread = business_store.get_thread(user_id, thread_id)
    if thread is None:
        raise_thread_not_found()
    current_version = thread["context_version"]
    if context_version is not None and context_version > current_version:
        raise HTTPException(422, detail={"error": error_info(ErrorCode.VALIDATION_FAILED, "上下文版本不存在")})
    result = {"current_context_version": current_version, "summaries": [], "next_cursor": None}
    try:
        with business_store.connection() as conn:
            rows = conn.execute(SUMMARY_SQL, (
                current_version, f"{user_id}:{thread_id}:v", context_version, context_version,
                cursor, cursor, limit + 1,
            )).fetchall()
            serde = PostgresSaver(conn).serde
    except UndefinedTable:
        # Echo-only installations may never have created checkpoint tables.
        return result

    summaries = []
    for row in rows[:limit]:
        item = {"context_version": row["context_version"], "checkpoint_id": row["checkpoint_id"],
                "created_at": row["created_at"], "summary": "", "cutoff_index": None,
                "file_path": None, "error": None}
        try:
            event = row["inline_event"]
            if row["type"] and row["type"] != "empty" and row["blob"] is not None:
                event = serde.loads_typed((row["type"], bytes(row["blob"])))
            if not isinstance(event, Mapping):
                item["error"] = "该快照的摘要数据缺失。"
            else:
                message = event.get("summary_message")
                content = message.get("content", "") if isinstance(message, Mapping) else message
                item.update(summary=extract_text(content) if content is not None else "",
                            cutoff_index=event.get("cutoff_index"), file_path=event.get("file_path"))
        except Exception:
            # Old serialization formats must not hide other readable summaries
            # or expose serialized payloads and connection details to the page.
            item["error"] = "该历史摘要无法解码。"
        summaries.append(item)
    result["summaries"] = summaries
    if len(rows) > limit:
        result["next_cursor"] = rows[limit - 1]["checkpoint_id"]
    return result
