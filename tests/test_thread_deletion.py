from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.auth import get_current_user
from app.business_store import business_store
from app.errors import ErrorCode, error_info
from app.main import create_app
from app.schemas import CurrentUser


@pytest.fixture
def api(monkeypatch):
    state = SimpleNamespace(threads={('alice', 'chat'), ('bob', 'chat')}, calls=[], busy=False)
    monkeypatch.setattr(business_store, 'start_api_request_log', lambda **kwargs: None)

    def delete(user, thread):
        state.calls.append((user, thread))
        if (user, thread) not in state.threads:
            return False
        if state.busy:
            raise HTTPException(409, detail={'error': error_info(ErrorCode.SESSION_BUSY)})
        state.threads.remove((user, thread))
        return True

    monkeypatch.setattr(business_store, 'delete_thread', delete)
    state.app = create_app()
    state.app.dependency_overrides[get_current_user] = lambda: CurrentUser(
        user_id='alice', username='alice', access_level=1, is_admin=False)
    state.client = TestClient(state.app)
    yield state
    state.client.close()


@pytest.mark.parametrize('path', ['/v1/threads/chat?user_id=alice', '/_ui/v1/threads/chat'])
def test_deletion_returns_empty_204_and_preserves_other_owners(api, path):
    response = api.client.delete(path)
    assert response.status_code == 204
    assert response.content == b''
    assert response.headers['cache-control'] == 'no-store'
    assert api.calls == [('alice', 'chat')]
    assert api.threads == {('bob', 'chat')}
    assert api.client.delete(path).status_code == 404


def test_workspace_requires_login_and_rejects_another_user_id(api):
    assert api.client.delete('/_ui/v1/threads/chat?user_id=bob').status_code == 403
    assert api.calls == []
    api.app.dependency_overrides.clear()
    assert api.client.delete('/_ui/v1/threads/chat').status_code == 401
    assert api.calls == []


def test_public_api_requires_business_id_and_uses_only_that_owner(api):
    assert api.client.delete('/v1/threads/chat').status_code == 422
    assert api.client.delete('/v1/threads/chat?user_id=').status_code == 422
    assert api.calls == []
    assert api.client.delete('/v1/threads/chat?user_id=missing').status_code == 404
    assert api.threads == {('alice', 'chat'), ('bob', 'chat')}


@pytest.mark.parametrize('path', ['/v1/threads/chat?user_id=alice', '/_ui/v1/threads/chat'])
def test_running_thread_is_a_conflict_and_remains_present(api, path):
    api.busy = True
    response = api.client.delete(path)
    assert response.status_code == 409
    assert response.json()['error']['code'] == 'SESSION_BUSY'
    assert ('alice', 'chat') in api.threads


def test_public_openapi_describes_delete_contract(api):
    operation = api.client.get('/openapi.json').json()['paths']['/v1/threads/{thread_id}']['delete']
    assert '204' in operation['responses']
    assert any(parameter['name'] == 'user_id' and parameter['required'] for parameter in operation['parameters'])
