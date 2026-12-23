import asyncio
from copy import deepcopy
from types import SimpleNamespace

from app.background_runs import subscribe_run
from app.sandbox.delivery import artifact_url


def test_sse_replay_preserves_artifact_links_and_event_ids():
    settings = SimpleNamespace(cos_secret_key="test")
    scope = dict(user_id="alice", thread_id="thread-a")
    options = dict(bucket="bucket", region="region", key="report.pdf", name="报告.pdf",
                   mime_type="application/pdf", size=20, etag="version")
    url = artifact_url(settings, scope, **options)
    preview = artifact_url(settings, scope, **options, preview=True)
    artifact = {"artifact_id": "report", "type": "file", "metadata": {"url": url, "preview_url": preview}}
    events = [{'sequence': 7, 'event': 'artifact.created', 'data': {'artifact': artifact}},
              {'sequence': 8, 'event': 'run.completed', 'data': {'artifacts': [artifact]}}]
    original = deepcopy(events)
    store = SimpleNamespace(read=lambda user, run, after: events)

    async def replay():
        return [chunk async for chunk in subscribe_run('alice', 'run-a', 6, store)]

    first, second = asyncio.run(replay())
    assert first.startswith('id: 7\nevent: artifact.created\n')
    assert all(url in chunk and preview in chunk for chunk in (first, second))
    assert second.startswith('id: 8\nevent: run.completed\n')
    assert events == original
