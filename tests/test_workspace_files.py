from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from app.api import threads
from app.auth import get_current_user
from app.sandbox import workspace
from app.schemas import CurrentUser


@pytest.fixture
def files_api(monkeypatch):
    settings = SimpleNamespace(sandbox_enabled=True, agent_backend='deepagents',
        cos_bucket='image-123', cos_region='ap-guangzhou', cos_secret_id='test-id', cos_secret_key='test-secret',
        sandbox_cos_bucket='sandbox-123', sandbox_cos_region='ap-shanghai', sandbox_cos_path='data/{reuse_key}')
    state = SimpleNamespace(settings=settings, result={}, calls=[], bindings=[], file_calls=[], content=b'# report\n',
                            closed=False, row={'storage_key': 'bound_session'},
                            user=CurrentUser(user_id='alice', username='alice', access_level=1, is_admin=False))
    monkeypatch.setattr(threads, 'get_settings', lambda: settings)
    monkeypatch.setattr(threads.business_store, 'get_thread', lambda user, thread:
                        {'thread_id': thread} if (user, thread) == ('alice', 'thread_a') else None)

    def binding(user, thread):
        state.bindings.append((user, thread))
        return state.row

    def list_objects(**kwargs):
        state.calls.append(kwargs)
        if isinstance(state.result, Exception):
            raise state.result
        return state.result

    def client(settings, *, region):
        assert region == 'ap-shanghai'
        def head_object(**kwargs):
            state.file_calls.append(('head', kwargs))
            return {'Content-Length': str(len(state.content)), 'ETag': 'current-version'}

        def get_object(**kwargs):
            state.file_calls.append(('get', kwargs))
            content = state.content[:workspace.MAX_TEXT_PREVIEW_BYTES] if 'Range' in kwargs else state.content
            return {'Body': SimpleNamespace(get_stream=lambda **kw: iter([content]),
                get_raw_stream=lambda: SimpleNamespace(close=lambda: setattr(state, 'closed', True)))}

        def download(**kwargs):
            state.file_calls.append(('download', kwargs))
            return 'https://storage.example/download?signature=short-lived'

        return SimpleNamespace(list_objects=list_objects, head_object=head_object,
                               get_object=get_object, get_presigned_download_url=download)

    monkeypatch.setattr(workspace, 'SandboxStore', lambda: SimpleNamespace(get=binding))
    monkeypatch.setattr(workspace, 'cos_client', client)
    app = FastAPI()
    app.include_router(threads.router)
    app.dependency_overrides[get_current_user] = lambda: state.user
    state.app = app
    with TestClient(app) as client:
        state.client = client
        yield state


def test_lists_only_bound_session_directory_with_files_and_folders(files_api):
    state = files_api
    state.result = {'CommonPrefixes': [{'Prefix': 'data/bound_session/reports/'}], 'Contents': [
        {'Key': 'data/bound_session/季度.csv', 'Size': '2048', 'LastModified': '2026-11-19T08:00:00Z'},
        {'Key': 'data/bound_session/', 'Size': '0'},
        {'Key': 'data/bound_session/hidden/nested.txt', 'Size': '8'},
        {'Key': 'data/another_session/secret.txt', 'Size': '99'},
    ]}
    response = state.client.get('/v1/threads/thread_a/files')
    assert response.status_code == 200
    data = response.json()
    assert data['enabled'] and data['initialized'] and data['path'] == '/workspace'
    assert [entry['name'] for entry in data['entries']] == ['reports', '季度.csv']
    assert data['entries'][0]['path'] == '/workspace/reports' and data['entries'][0]['kind'] == 'directory'
    assert data['entries'][1]['size_bytes'] == 2048
    assert state.calls == [dict(Bucket='sandbox-123', Prefix='data/bound_session/',
                                Delimiter='/', Marker='', MaxKeys=100)]
    assert state.bindings == [('alice', 'thread_a')]
    assert 'another_session' not in response.text and 'test-secret' not in response.text


def test_mp4_preview_streams_from_private_cos_without_loading_entire_video(files_api):
    state = files_api
    path = '/workspace/generated/videos/result.mp4'
    state.content = b'\x00\x00\x00\x18ftypmp42'
    response = state.client.get('/v1/threads/thread_a/files/preview', params={'path': path})
    assert response.status_code == 200 and response.json()['kind'] == 'video'
    response = state.client.get('/v1/threads/thread_a/files/content', params={'path': path}, follow_redirects=False)
    assert response.status_code == 307
    request = [options for action, options in state.file_calls if action == 'download'][-1]
    assert request['Bucket'] == 'sandbox-123'
    assert request['Key'] == 'data/bound_session/generated/videos/result.mp4'
    assert request['Params']['response-content-type'] == 'video/mp4'
    assert request['Params']['response-content-disposition'].startswith('inline;')
    assert not any(action == 'get' for action, _ in state.file_calls)


def test_unicode_directory_and_pagination_are_scoped_to_that_directory(files_api):
    state = files_api
    state.result = {'Contents': [{'Key': 'data/bound_session/报表/一.csv', 'Size': '1'}],
                    'IsTruncated': 'true', 'NextMarker': 'data/bound_session/报表/一.csv'}
    response = state.client.get('/v1/threads/thread_a/files', params={'path': '/workspace/报表/'})
    assert response.status_code == 200
    assert response.json()['path'] == '/workspace/报表'
    cursor = response.json()['next_cursor']
    state.result = {'Contents': [{'Key': 'data/bound_session/报表/二.csv', 'Size': '0'}], 'IsTruncated': False}
    response = state.client.get('/v1/threads/thread_a/files', params={'path': '/workspace/报表', 'cursor': cursor})
    assert response.json()['entries'][0]['name'] == '二.csv'
    assert response.json()['next_cursor'] is None
    assert state.calls[-1]['Prefix'] == 'data/bound_session/报表/' and state.calls[-1]['Marker'] == cursor


@pytest.mark.parametrize('path', ['/etc', '/workspace/../other', 'relative', '/workspace-other', '/workspace/a\\b'])
def test_invalid_directories_cannot_query_cos(files_api, path):
    response = files_api.client.get('/v1/threads/thread_a/files', params={'path': path})
    assert response.status_code == 400
    assert not files_api.calls


def test_pagination_cannot_escape_current_directory(files_api):
    response = files_api.client.get('/v1/threads/thread_a/files', params={'cursor': 'data/other/private'})
    assert response.status_code == 400
    assert not files_api.calls


def test_another_users_thread_is_denied_before_storage_lookup(files_api):
    response = files_api.client.get('/v1/threads/thread_b/files')
    assert response.status_code == 404
    assert not files_api.bindings and not files_api.calls
    files_api.user = files_api.user.model_copy(update={'user_id': 'bob'})
    assert files_api.client.get('/v1/threads/thread_a/files').status_code == 404
    assert not files_api.bindings and not files_api.calls


def test_unauthenticated_requests_cannot_query_storage(files_api):
    files_api.app.dependency_overrides.pop(get_current_user)
    assert files_api.client.get('/v1/threads/thread_a/files').status_code == 401
    assert not files_api.bindings and not files_api.calls


def test_no_sandbox_binding_returns_empty_without_creating_a_sandbox(files_api):
    files_api.row = None
    response = files_api.client.get('/v1/threads/thread_a/files')
    assert response.status_code == 200
    assert response.json()['initialized'] is False
    assert response.json()['entries'] == []
    assert not files_api.calls


def test_disabled_sandbox_returns_empty_without_storage_lookup(files_api):
    files_api.settings.sandbox_enabled = False
    response = files_api.client.get('/v1/threads/thread_a/files')
    assert response.status_code == 200 and response.json()['enabled'] is False
    assert not files_api.bindings and not files_api.calls


def test_cloud_errors_are_redacted_and_invalid_configuration_is_explicit(files_api):
    files_api.result = RuntimeError('secret-signed-url-and-credentials')
    response = files_api.client.get('/v1/threads/thread_a/files')
    assert response.status_code == 502
    assert 'secret-signed-url' not in response.text
    files_api.settings.sandbox_cos_path = ''
    assert files_api.client.get('/v1/threads/thread_a/files').status_code == 503


def test_previews_saved_unicode_markdown_without_starting_a_sandbox(files_api):
    files_api.content = '# 中文报告\n\n<script>unsafe</script>'.encode()
    response = files_api.client.get('/v1/threads/thread_a/files/preview', params={'path': '/workspace/报告.md'})
    assert response.status_code == 200
    assert response.json()['kind'] == 'text' and response.json()['text'].startswith('# 中文报告')
    assert response.headers['cache-control'] == 'private, no-store'
    assert files_api.file_calls == [
        ('head', dict(Bucket='sandbox-123', Key='data/bound_session/报告.md')),
        ('get', dict(Bucket='sandbox-123', Key='data/bound_session/报告.md', IfMatch='current-version')),
    ]
    assert files_api.closed and files_api.bindings == [('alice', 'thread_a')]


def test_large_text_preview_reads_a_bounded_range(files_api):
    files_api.content = b'A' * (workspace.MAX_TEXT_PREVIEW_BYTES + 100)
    response = files_api.client.get('/v1/threads/thread_a/files/preview', params={'path': '/workspace/long.txt'})
    assert response.json()['truncated']
    assert len(response.json()['text']) == workspace.MAX_TEXT_PREVIEW_BYTES
    assert files_api.file_calls[-1][1]['Range'] == f'bytes=0-{workspace.MAX_TEXT_PREVIEW_BYTES - 1}'
    assert files_api.closed


@pytest.mark.parametrize('endpoint', ['preview', 'content'])
@pytest.mark.parametrize('path', ['/workspace/../secret', '/etc/passwd', '/workspace/a\\b', '/workspace'])
def test_preview_and_download_reject_escaped_paths(files_api, endpoint, path):
    response = files_api.client.get(f'/v1/threads/thread_a/files/{endpoint}', params={'path': path})
    assert response.status_code == 400
    assert not files_api.file_calls


@pytest.mark.parametrize('endpoint', ['preview', 'content'])
def test_file_content_requires_authentication_and_thread_ownership(files_api, endpoint):
    params = {'path': '/workspace/private.md'}
    assert files_api.client.get(f'/v1/threads/other/files/{endpoint}', params=params).status_code == 404
    assert not files_api.bindings and not files_api.file_calls
    files_api.app.dependency_overrides.pop(get_current_user)
    assert files_api.client.get(f'/v1/threads/thread_a/files/{endpoint}', params=params).status_code == 401
    assert not files_api.file_calls


@pytest.mark.parametrize('name,content,mime', [('report.pdf', b'%PDF-1.7 test', 'application/pdf'),
    ('image.png', b'\x89PNG\r\n\x1a\nimage', 'image/png')])
def test_media_is_served_inline_only_after_type_validation(files_api, name, content, mime):
    files_api.content = content
    response = files_api.client.get('/v1/threads/thread_a/files/content', params={'path': f'/workspace/{name}'})
    assert response.status_code == 200 and response.content == content
    assert response.headers['content-type'] == mime
    assert response.headers['content-disposition'].startswith('inline;')
    assert response.headers['x-content-type-options'] == 'nosniff'
    assert files_api.closed


def test_active_content_is_only_plain_text_and_never_served_inline(files_api):
    files_api.content = b'<svg onload="alert(1)"></svg>'
    params = {'path': '/workspace/image.svg'}
    response = files_api.client.get('/v1/threads/thread_a/files/preview', params=params)
    assert response.json()['kind'] == 'text' and response.json()['text'].startswith('<svg')
    assert files_api.client.get('/v1/threads/thread_a/files/content', params=params).status_code == 415
    files_api.content = b'<html>fake PDF</html>'
    assert files_api.client.get('/v1/threads/thread_a/files/content', params={'path': '/workspace/fake.pdf'}).status_code == 415


def test_office_files_offer_download_without_attempting_to_read_binary_content(files_api):
    params = {'path': '/workspace/报表.xlsx'}
    response = files_api.client.get('/v1/threads/thread_a/files/preview', params=params)
    assert response.json()['kind'] == 'unsupported'
    assert all(kind == 'head' for kind, _ in files_api.file_calls)
    response = files_api.client.get('/v1/threads/thread_a/files/content', params={**params, 'download': True}, follow_redirects=False)
    assert response.status_code == 307 and 'storage.example' in response.headers['location']
    kind, request = files_api.file_calls[-1]
    assert kind == 'download' and request['Key'] == 'data/bound_session/报表.xlsx'
    assert request['Params']['response-content-type'] == 'application/octet-stream'
