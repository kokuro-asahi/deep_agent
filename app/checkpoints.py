"""Route synchronous LangGraph checkpoint operations by storage thread ID."""

from zlib import crc32

from langgraph.checkpoint.postgres import PostgresSaver


class ThreadPostgresSaver(PostgresSaver):
    """Share a pool, but keep each PostgresSaver's cursor lock independent."""

    def __init__(self, pool, count: int):
        super().__init__(pool)
        self.savers = tuple(PostgresSaver(pool, serde=self.serde) for _ in range(count))

    def _saver(self, config):
        thread_id = (config or {}).get("configurable", {}).get("thread_id", "")
        return self.savers[crc32(str(thread_id).encode()) % len(self.savers)]

    def get_tuple(self, config):
        return self._saver(config).get_tuple(config)

    def list(self, config, *, filter=None, before=None, limit=None):
        return self._saver(config).list(config, filter=filter, before=before, limit=limit)

    def put(self, config, checkpoint, metadata, new_versions):
        return self._saver(config).put(config, checkpoint, metadata, new_versions)

    def put_writes(self, config, writes, task_id, task_path=""):
        return self._saver(config).put_writes(config, writes, task_id, task_path)

    def delete_thread(self, thread_id):
        self._saver({"configurable": {"thread_id": thread_id}}).delete_thread(thread_id)

    def get_delta_channel_history(self, *, config, channels):
        return self._saver(config).get_delta_channel_history(config=config, channels=channels)
