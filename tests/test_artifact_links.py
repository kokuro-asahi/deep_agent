import asyncio
from copy import deepcopy
from functools import partial
from types import SimpleNamespace

import pytest

from app import artifact_links
from app.background_runs import subscribe_run
from app.sandbox.delivery import artifact_url
from app.schemas import RunResponse


@pytest.fixture
def links(monkeypatch):
    settings = SimpleNamespace(cos_secret_key='unit-test-secret')
    state = SimpleNamespace(calls=[], heads=[], metadata={'ETag': 'version-1', 'Content-Length': '20'})

    def presign(**kwargs):
        state.calls.append(kwargs)
        return 'https://sandbox-123.cos.ap-shanghai.myqcloud.com/' + kwargs['Key'] + '?signature=' + str(len(state.calls))

    def head(**kwargs):
        state.heads.append(kwargs)
        return state.metadata

    def client(config, *, region):
        assert config is settings and region == 'ap-shanghai'
        return SimpleNamespace(head_object=head, get_presigned_download_url=presign)

    monkeypatch.setattr(artifact_links, 'get_settings', lambda: settings)
    monkeypatch.setattr(artifact_links, 'cos_client', client)
    scope = dict(user_id='alice', thread_id='thread-a')
    options = dict(bucket='sandbox-123', region='ap-shanghai', key='saved/report.pdf', name='报告.pdf',
                   mime_type='application/pdf', size=20, etag='version-1')
    state.url = artifact_url(settings, scope, **options)
    state.preview = artifact_url(settings, scope, **options, preview=True)
    state.artifact = {'artifact_id': 'report', 'type': 'file', 'metadata': {
        'url': state.url, 'preview_url': state.preview, 'mime_type': 'application/pdf', 'expires_at': None}}
    return state


def test_public_links_sign_downloads_and_inline_previews_without_mutating_history(links):
    source = {'artifacts': [links.artifact], 'messages': [{'assistant': {'content': [links.artifact]}}]}
    saved = deepcopy(source)
    result = artifact_links.public_artifact_links(source, user_id='alice')
    metadata = result['artifacts'][0]['metadata']
    assert metadata['url'].startswith('https://sandbox-123.cos.ap-shanghai.myqcloud.com/')
    assert metadata['preview_url'] != metadata['url']
    assert metadata['expires_at']
    assert source == saved
    assert result['messages'][0]['assistant']['content'][0]['metadata'] == metadata
    assert len(links.calls) == 2  # Repeated links within one response are signed once.
    assert all(call['Expired'] == 3600 for call in links.calls)
    assert links.calls[0]['Params']['response-content-disposition'].startswith('attachment;')
    assert links.calls[1]['Params']['response-content-disposition'].startswith('inline;')
    assert links.calls[1]['Params']['response-content-type'] == 'application/pdf'
    refreshed = artifact_links.public_artifact_links(source, user_id='alice')
    assert refreshed['artifacts'][0]['metadata']['url'] != metadata['url']


def test_public_links_accept_response_models(links):
    response = RunResponse(run_id='run-a', user_id='alice', thread_id='thread-a', status='completed',
                           artifacts=[links.artifact])
    result = artifact_links.public_artifact_links(response, user_id='alice')
    assert result['artifacts'][0]['metadata']['url'].startswith('https://')
    assert response.artifacts[0]['metadata']['url'] == links.url


def test_unavailable_or_changed_objects_retain_their_durable_error_endpoint(links, monkeypatch):
    links.metadata = {'ETag': 'overwritten', 'Content-Length': '20'}
    assert artifact_links.public_artifact_links(links.artifact, user_id='alice') == links.artifact
    assert not links.calls
    monkeypatch.setattr(artifact_links, 'cos_client', lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError('private SDK error')))
    assert artifact_links.public_artifact_links(links.artifact, user_id='alice') == links.artifact


def test_links_are_not_signed_for_other_users_or_invalid_descriptors(links):
    assert artifact_links.public_artifact_links(links.artifact, user_id='bob') == links.artifact
    tampered = {'url': links.url.replace('/sandbox/', '/sandbox/x')}
    assert artifact_links.public_artifact_links(tampered, user_id='alice') == tampered
    external = {'url': 'https://external.example/result.pdf', 'text': links.url}
    assert artifact_links.public_artifact_links(external, user_id='alice') == external
    assert not links.calls and not links.heads


def test_sse_replay_resigns_artifacts_and_preserves_event_ids_and_storage(links):
    events = [{'sequence': 7, 'event': 'artifact.created', 'data': {'artifact': links.artifact}},
              {'sequence': 8, 'event': 'run.completed', 'data': {'artifacts': [links.artifact]}}]
    original = deepcopy(events)
    store = SimpleNamespace(read=lambda user, run, after: events)

    async def replay():
        return [chunk async for chunk in subscribe_run('alice', 'run-a', 6, store,
            transform=partial(artifact_links.public_artifact_links, user_id='alice'))]

    first, second = asyncio.run(replay())
    assert first.startswith('id: 7\nevent: artifact.created\n')
    assert 'https://sandbox-123.cos.ap-shanghai.myqcloud.com/' in first
    assert second.startswith('id: 8\nevent: run.completed\n')
    assert events == original
