"""Read a conversation's saved compression summary without modifying its state."""

import argparse
import json
import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


def positive_int(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("上下文版本必须大于 0")
    return number


def main() -> None:
    parser = argparse.ArgumentParser(description="只读查看会话 checkpoint 中保存的压缩摘要。")
    parser.add_argument("--user-id", required=True, help="用户 ID")
    parser.add_argument("--thread-id", required=True, help="业务会话 ID（agent_threads.thread_id）")
    parser.add_argument("--context-version", type=positive_int, help="历史上下文版本；默认使用当前版本")
    parser.add_argument("--checkpoint-id", help="指定快照 ID；默认读取最新快照")
    parser.add_argument("--checkpoint-ns", default="", help="checkpoint 命名空间；主 Agent 默认为空")
    args = parser.parse_args()

    from psycopg import Error, connect
    from psycopg.rows import dict_row
    from langgraph.checkpoint.postgres import PostgresSaver
    from app.runtime import runtime

    try:
        with connect(
            runtime.build_database_uri(),
            autocommit=True,
            row_factory=dict_row,
            connect_timeout=10,
            options="-c default_transaction_read_only=on",
        ) as conn:
            row = conn.execute(
                """SELECT checkpoint_thread_id, context_version FROM agent_threads
                   WHERE user_id = %s AND thread_id = %s""",
                (args.user_id, args.thread_id),
            ).fetchone()
            if not row:
                parser.exit(1, "未找到该用户的会话。\n")

            version = args.context_version or row["context_version"]
            storage_id = (
                runtime.storage_thread_id(args.user_id, args.thread_id, version)
                if args.context_version is not None else row["checkpoint_thread_id"]
            )
            configurable = {"thread_id": storage_id, "checkpoint_ns": args.checkpoint_ns}
            if args.checkpoint_id:
                configurable["checkpoint_id"] = args.checkpoint_id
            saved = PostgresSaver(conn).get_tuple({"configurable": configurable})
    except Error:
        parser.exit(1, "PostgreSQL 读取失败，请检查项目 .env 中的 PG_* 配置、网络及读取权限。\n")

    if saved is None:
        parser.exit(1, "未找到对应 checkpoint，请检查上下文版本、快照 ID 和命名空间。\n")

    print(f"存储线程：{storage_id}")
    print(f"上下文版本：{version}")
    print(f"Checkpoint：{saved.checkpoint['id']}")
    print(f"创建时间：{saved.checkpoint['ts']}")
    state = saved.checkpoint.get("channel_values", {})
    event = state.get("_summarization_event")
    if not event:
        print("\n该快照没有 _summarization_event，未发现当前摘要机制保存的压缩摘要。")
        print("历史版本可能采用其他摘要格式；这不代表该会话没有消息记录。")
        return

    message = event.get("summary_message")
    content = message.get("content") if isinstance(message, dict) else getattr(message, "content", None)
    print("\n摘要正文：")
    if isinstance(content, str):
        print(content)
    elif content is not None:
        print(json.dumps(content, ensure_ascii=False, indent=2))
    else:
        print("摘要事件存在，但没有可读取的 summary_message.content。")
    print(f"\n摘要截止位置：{event.get('cutoff_index')}")
    print(f"原始历史归档虚拟路径：{event.get('file_path') or '无'}")


if __name__ == "__main__":
    main()
