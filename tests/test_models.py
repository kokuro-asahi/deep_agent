import asyncio
import json

import pytest
from fastapi.testclient import TestClient
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import Field

from app.agent import AgentClient
from app.auth import get_current_user
from app.business_store import business_store
from app.config import Settings, _model_profiles_env, _model_temperature
from app.main import create_app
from app.model_messages import model_messages
from app.models import ModelConnectionSpec, available_models, resolve_model, request_model_spec
from app.runtime import AgentRuntime
from app.schemas import CurrentUser, RunRequest
from app.services import RunService


@pytest.fixture
def settings(monkeypatch):
    monkeypatch.setattr(Settings, 'agent_model', 'model-a')
    monkeypatch.setattr(Settings, 'agent_models', ('model-b', 'model-a', 'model-b'))
    monkeypatch.setattr(Settings, 'agent_model_configs', ())
    monkeypatch.setattr(Settings, 'subagents_enabled', False)
    monkeypatch.setattr(Settings, 'sandbox_enabled', False)
    return Settings()


def independent_profiles():
    return _model_profiles_env(json.dumps([
        {'id': 'model-a', 'name': '服务 A', 'model': 'same-upstream-model',
         'base_url': 'https://gateway-a.invalid/v1', 'api_key_env': 'MODEL_A_API_KEY'},
        {'id': 'model-b', 'name': '服务 B', 'model': 'same-upstream-model',
         'base_url': 'https://gateway-b.invalid/v1', 'api_key_env': 'MODEL_B_API_KEY'},
    ]))


@pytest.fixture
def client(monkeypatch, settings):
    monkeypatch.setattr(business_store, 'start_api_request_log', lambda **kwargs: None)
    app = create_app()
    client = TestClient(app)  # No lifespan: never start production services.
    yield client
    client.close()


def test_catalog_includes_default_deduplicates_and_requires_ui_login(client, settings):
    assert available_models(settings) == ['model-a', 'model-b']
    assert resolve_model(None, settings) == 'model-a'
    assert client.get('/_ui/v1/models').status_code == 401
    client.app.dependency_overrides[get_current_user] = lambda: CurrentUser(
        user_id='u', username='alice', access_level=1, is_admin=False)
    expected = {'default_model': 'model-a', 'models': [
        {'id': 'model-a', 'name': 'model-a'}, {'id': 'model-b', 'name': 'model-b'}]}
    for path in ('/v1/models', '/_ui/v1/models'):
        response = client.get(path)
        assert response.status_code == 200
        assert response.json() == expected
        assert response.headers['cache-control'] == 'no-store'


def test_catalog_without_additional_configuration_keeps_default(monkeypatch, settings):
    monkeypatch.setattr(settings, 'agent_models', ())
    assert available_models(settings) == ['model-a']


def test_provider_client_uses_selected_model_and_existing_gateway(monkeypatch, settings):
    monkeypatch.setattr(settings, 'openai_api_key', 'unit-test-key')
    monkeypatch.setattr(settings, 'openai_base_url', 'https://gateway.invalid/v1')
    monkeypatch.setattr('langchain_openai.ChatOpenAI', lambda **kwargs: kwargs)
    runtime = AgentRuntime(settings)
    selected = runtime.create_model(model_id='model-b')
    assert selected['model'] == 'model-b'
    assert selected['base_url'] == 'https://gateway.invalid/v1'
    assert selected['api_key'] == 'unit-test-key'
    assert runtime.create_model()['model'] == 'model-a'


def test_independent_connections_and_default_do_not_need_global_credentials(monkeypatch, settings):
    monkeypatch.setattr(settings, 'agent_model_configs', independent_profiles())
    monkeypatch.setattr(settings, 'openai_api_key', None)
    monkeypatch.setattr(settings, 'openai_base_url', None)
    monkeypatch.setenv('MODEL_A_API_KEY', 'test-key-a')
    monkeypatch.setenv('MODEL_B_API_KEY', 'test-key-b')
    monkeypatch.setattr('langchain_openai.ChatOpenAI', lambda **kwargs: kwargs)
    runtime = AgentRuntime(settings)
    first, second = runtime.create_model(), runtime.create_model(model_id='model-b')
    assert first['model'] == second['model'] == 'same-upstream-model'
    assert first['base_url'] == 'https://gateway-a.invalid/v1'
    assert second['base_url'] == 'https://gateway-b.invalid/v1'
    assert first['api_key'] == 'test-key-a'
    assert second['api_key'] == 'test-key-b'
    assert runtime.create_model(model_id='model-a') == first


def test_missing_profile_key_does_not_fall_back_to_another_service(monkeypatch, settings):
    monkeypatch.setattr(settings, 'agent_model_configs', independent_profiles())
    monkeypatch.delenv('MODEL_B_API_KEY', raising=False)
    monkeypatch.setattr(settings, 'openai_api_key', 'must-not-be-used')
    with pytest.raises(RuntimeError, match='MODEL_B_API_KEY'):
        AgentRuntime(settings).create_model(model_id='model-b')


def test_public_catalog_only_exposes_alias_and_display_name(client, settings, monkeypatch):
    monkeypatch.setattr(Settings, 'agent_model_configs', independent_profiles())
    monkeypatch.setattr(Settings, 'agent_models', ())
    monkeypatch.setenv('MODEL_A_API_KEY', 'never-expose-key-a')
    monkeypatch.setenv('MODEL_B_API_KEY', 'never-expose-key-b')
    client.app.dependency_overrides[get_current_user] = lambda: CurrentUser(
        user_id='u', username='alice', access_level=1, is_admin=False)
    for path in ('/v1/models', '/_ui/v1/models'):
        response = client.get(path)
        assert response.status_code == 200
        assert response.json() == {'default_model': 'model-a', 'models': [
            {'id': 'model-a', 'name': '服务 A'}, {'id': 'model-b', 'name': '服务 B'}]}
        for private in ('never-expose', 'gateway-a', 'gateway-b', 'API_KEY', 'same-upstream-model'):
            assert private not in response.text


def test_profile_defaults_and_automatic_catalog_membership(monkeypatch, settings):
    profiles = _model_profiles_env('[{"id":"third","base_url":"http://localhost:1234/v1","api_key_env":"LOCAL_KEY"}]')
    assert profiles[0].name == profiles[0].model == 'third'
    monkeypatch.setattr(settings, 'agent_model_configs', profiles)
    assert available_models(settings) == ['model-a', 'model-b', 'third']
    assert resolve_model('third', settings) == 'third'
    assert _model_profiles_env(None) == _model_profiles_env('') == ()


@pytest.mark.parametrize('value', [
    '{bad-json', '{}', '[null]',
    '[{"id":"x"}]',
    '[{"id":"x","base_url":"https://gateway.invalid/v1","api_key_env":""}]',
    '[{"id":"x","base_url":"https://gateway.invalid/v1","api_key_env":"not-a-variable"}]',
    '[{"id":"x","base_url":"file:///tmp/model","api_key_env":"KEY"}]',
    '[{"id":"x","base_url":"https://secret:password@gateway.invalid/v1","api_key_env":"KEY"}]',
    '[{"id":"x","base_url":"https://gateway.invalid/v1?key=secret","api_key_env":"KEY"}]',
    '[{"id":"x","base_url":"https://gateway.invalid/v1","api_key_env":"KEY","api_key":"secret"}]',
    '[{"id":"x","base_url":"https://a.invalid","api_key_env":"KEY"},{"id":"x","base_url":"https://b.invalid","api_key_env":"KEY"}]',
])
def test_invalid_profiles_fail_with_safe_configuration_errors(value):
    with pytest.raises(ValueError, match='AGENT_MODEL_CONFIGS') as error:
        _model_profiles_env(value)
    assert 'secret' not in str(error.value)
    assert 'password' not in str(error.value)


@pytest.mark.parametrize('stream', [False, True])
@pytest.mark.parametrize('path', ['/v1/runs', '/_ui/v1/runs'])
def test_unknown_model_rejected_before_run_creation(client, stream, path):
    client.app.dependency_overrides[get_current_user] = lambda: CurrentUser(
        user_id='u', username='alice', access_level=1, is_admin=False)
    response = client.post(path, json={'user_id': 'u', 'thread_id': 'existing',
        'model': 'unconfigured-model', 'stream': stream, 'content': [{'type': 'text', 'text': 'hello'}]})
    assert response.status_code == 422
    assert '所选模型不可用' in response.json()['error']['message']


def test_prepared_run_passes_selected_model_to_its_own_client(settings):
    first, second = RunService(), RunService()
    # Reservation already exists; preparation must still select the request's model.
    first._run_guard = object()
    second._run_guard = object()
    body = {'user_id': 'u', 'thread_id': 'chat', 'content': [{'type': 'text', 'text': 'hello'}]}
    asyncio.run(first.prepare_run(RunRequest(**body, model='model-b')))
    asyncio.run(second.prepare_run(RunRequest(**body)))
    assert first.agent.model_id == 'model-b'
    assert second.agent.model_id is None
    assert settings.agent_model == 'model-a'


@pytest.mark.parametrize('stream', [False, True])
@pytest.mark.parametrize('path', ['/v1/runs', '/_ui/v1/runs'])
def test_request_supplies_model_url_and_key_for_each_turn(client, monkeypatch, stream, path):
    client.app.dependency_overrides[get_current_user] = lambda: CurrentUser(
        user_id='u', username='alice', access_level=1, is_admin=False)
    monkeypatch.setattr('langchain_openai.ChatOpenAI', lambda **kwargs: kwargs)
    captured = []

    async def prepare(service, request):
        service._run_guard = object()
        await service.prepare_run(request)
        captured.append(AgentRuntime(Settings()).create_model(model_spec=service.agent.model_spec))
        return {'run_id': 'r', 'user_id': 'u', 'thread_id': 'existing',
                'status': 'running' if stream else 'completed', 'message': 'ok'}

    async def validate(service, request):
        pass

    monkeypatch.setattr(RunService, 'validate_thread_exists', validate)
    monkeypatch.setattr(RunService, 'run_json', prepare)
    monkeypatch.setattr('app.api.runs.background_runs.submit', prepare)
    body = {'user_id': 'u', 'thread_id': 'existing', 'stream': stream,
            'content': [{'type': 'text', 'text': 'hello'}]}
    for model, base_url, api_key in [
        ('not-in-server-list', 'https://request-a.invalid/v1', 'request-key-a'),
        ('/ai/qwen3.8_27b', 'http://127.0.0.1:8616/v1', 'request-key-b'),
    ]:
        response = client.post(path, json={**body, 'model': model, 'base_url': base_url, 'api_key': api_key})
        assert response.status_code == (202 if stream else 200)
        assert 'request-key-' not in response.text
        assert 'api_key' not in response.json()
    assert captured[0]['model'] == 'not-in-server-list'
    assert captured[0]['api_key'] == 'request-key-a'
    assert captured[0]['base_url'] == 'https://request-a.invalid/v1'
    assert captured[1]['model'] == '/ai/qwen3.8_27b'
    assert captured[1]['api_key'] == 'request-key-b'
    assert captured[1]['base_url'] == 'http://127.0.0.1:8616/v1'


@pytest.mark.parametrize('overrides', [
    {'model': None}, {'base_url': None}, {'api_key': None}, {'api_key': ''}, {'api_key': '   '},
    {'base_url': 'file:///tmp/model'}, {'base_url': 'https://user:password@gateway.invalid/v1'},
    {'base_url': 'https://gateway.invalid:invalid/v1'}, {'api_key': 123},
    {'api_key': 'x' * 16385}, {'api_key_env': 'PG_PASSWORD'},
])
def test_invalid_request_connections_rejected_before_execution(client, monkeypatch, overrides):
    monkeypatch.setattr('langchain_openai.ChatOpenAI', lambda **kwargs: pytest.fail('Must reject before any model call'))
    body = {'user_id': 'u', 'thread_id': 'existing', 'model': 'arbitrary',
        'base_url': 'https://gateway.invalid/v1', 'api_key': 'must-not-leak',
        'content': [{'type': 'text', 'text': 'hello'}]}
    response = client.post('/v1/runs', json={**body, **overrides})
    assert response.status_code == 422
    assert 'must-not-leak' not in response.text


def test_request_connection_with_missing_key_is_rejected(client, monkeypatch):
    response = client.post('/v1/runs', json={'user_id': 'u', 'thread_id': 'existing', 'model': 'arbitrary',
        'base_url': 'https://gateway.invalid/v1',
        'content': [{'type': 'text', 'text': 'hello'}]})
    assert response.status_code == 422
    assert 'api_key' in response.json()['details'][0]['msg']


def test_request_key_is_secret_in_serialization_and_connection_repr(settings):
    request = RunRequest(user_id='u', thread_id='chat', model='custom-model',
        base_url='https://request.invalid/v1', api_key='sk-private-request-key',
        content=[{'type': 'text', 'text': 'hello'}])
    spec = request_model_spec(request, settings)
    for value in (repr(request), request.model_dump_json(), repr(spec)):
        assert 'sk-private-request-key' not in value
    assert spec.api_key.get_secret_value() == 'sk-private-request-key'
    assert RunRequest.model_json_schema()['properties']['api_key']['anyOf'][0]['writeOnly'] is True


def test_request_does_not_use_server_environment_as_a_credential(client, monkeypatch):
    monkeypatch.setenv('PG_PASSWORD', 'server-secret-must-not-leak')
    response = client.post('/v1/runs', json={'user_id': 'u', 'thread_id': 'existing',
        'model': 'model-a', 'api_key_env': 'PG_PASSWORD',
        'content': [{'type': 'text', 'text': 'hello'}]})
    assert response.status_code == 422
    assert 'server-secret-must-not-leak' not in response.text


def test_request_model_guard_uses_the_selected_connection_without_global_credentials(monkeypatch, settings):
    monkeypatch.setattr(Settings, 'agent_backend', 'deepagents')
    monkeypatch.setattr(Settings, 'model_guard_enabled', True)
    monkeypatch.setattr(Settings, 'openai_api_key', None)
    monkeypatch.setattr(Settings, 'openai_base_url', None)
    captured = []

    class GuardModel:
        def invoke(self, messages):
            return '{"action":"allow"}'

    def create(**kwargs):
        captured.append(kwargs)
        return GuardModel()

    monkeypatch.setattr('langchain_openai.ChatOpenAI', create)
    monkeypatch.setattr('app.runtime.runtime', AgentRuntime(settings))
    service = RunService()
    service._run_guard = object()
    request = RunRequest(user_id='u', thread_id='chat', model='new-model',
        base_url='https://request.invalid/v1', api_key='request-key',
        content=[{'type': 'text', 'text': 'hello'}])

    async def check():
        await service.prepare_run(request)
        return await service.model_guard.check([{'type': 'text', 'text': 'hello'}])

    assert asyncio.run(check())['blocked'] is False
    assert captured[0]['model'] == 'new-model'
    assert captured[0]['base_url'] == 'https://request.invalid/v1'
    assert captured[0]['api_key'] == 'request-key'
    assert captured[0]['temperature'] == 0


class RecordingModel(FakeMessagesListChatModel):
    received: list[list] = Field(default_factory=list)

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, **kwargs):
        self.received.append(list(messages))
        return super()._generate(messages, **kwargs)


@pytest.mark.parametrize('stream', [False, True])
@pytest.mark.parametrize('connection_mode', ['shared', 'profiles', 'request'])
def test_switching_models_preserves_checkpoint_and_isolates_other_runs(monkeypatch, settings, stream, connection_mode):
    monkeypatch.setattr(Settings, 'agent_backend', 'deepagents')
    runtime = AgentRuntime(settings)
    runtime.checkpointer = InMemorySaver()
    models = {name: RecordingModel(responses=[AIMessage(content=name)]) for name in ('model-a', 'model-b')}
    if connection_mode != 'shared':
        if connection_mode == 'profiles':
            monkeypatch.setattr(settings, 'agent_model_configs', independent_profiles())
        monkeypatch.setenv('MODEL_A_API_KEY', 'test-key-a')
        monkeypatch.setenv('MODEL_B_API_KEY', 'test-key-b')
        monkeypatch.setenv('MODEL_A_BASE_URL', 'https://gateway-a.invalid/v1')
        monkeypatch.setenv('MODEL_B_BASE_URL', 'https://gateway-b.invalid/v1')
        monkeypatch.setattr('langchain_openai.ChatOpenAI', lambda **kwargs:
            models['model-a' if kwargs['base_url'] == 'https://gateway-a.invalid/v1' else 'model-b'])
    else:
        monkeypatch.setattr(runtime, 'create_model', lambda **kwargs: models[kwargs.get('model_id', 'model-a')])
    monkeypatch.setattr('app.runtime.get_agent_tools', lambda skills: [])
    monkeypatch.setattr('app.agent.runtime', runtime)
    first, second = AgentClient(settings), AgentClient(settings)
    first.model_id, second.model_id = 'model-a', 'model-b'
    if connection_mode == 'request':
        first.model_spec = ModelConnectionSpec('same-upstream-model', 'https://gateway-a.invalid/v1', 'test-key-a')
        second.model_spec = ModelConnectionSpec('same-upstream-model', 'https://gateway-b.invalid/v1', 'test-key-b')

    async def invoke(client, text, thread='chat'):
        messages = model_messages('general_assistant', None, [{'type': 'text', 'text': text}])
        if stream:
            events = [event async for event in client.astream_events(messages, 'u', thread, 1, [])]
            return ''.join(event['text'] for event in events if event['type'] == 'text')
        return (await client.ainvoke(messages, 'u', thread, 1, []))['message']

    async def run():
        assert await invoke(first, 'remember the first turn') == 'model-a'
        assert await invoke(second, 'continue with model b') == 'model-b'
        assert await invoke(first, 'separate conversation', 'other') == 'model-a'

    asyncio.run(run())
    received = [message.text for message in models['model-b'].received[0]]
    assert 'remember the first turn' in received
    assert 'model-a' in received
    assert 'continue with model b' in received
    assert 'remember the first turn' not in [message.text for message in models['model-a'].received[-1]]
    if connection_mode == 'request':
        assert runtime._agents_by_skill_set == {}
    else:
        assert runtime.get_agent([], model_id='model-a') is runtime.get_agent([], model_id='model-a')
        assert runtime.get_agent([], model_id='model-a') is not runtime.get_agent([], model_id='model-b')


@pytest.mark.parametrize('value, expected', [('0', 0), ('0.75', 0.75), ('bad', 0.2), ('3', 0.2)])
def test_model_temperature(monkeypatch, settings, value, expected):
    monkeypatch.setenv('MODEL_TEMPERATURE', value)
    monkeypatch.setattr(settings, "model_temperature", _model_temperature())
    monkeypatch.setattr(settings, "openai_api_key", "unit-test-key")
    monkeypatch.setattr('langchain_openai.ChatOpenAI', lambda **kwargs: kwargs)
    runtime = AgentRuntime(settings)
    assert runtime.create_model()['temperature'] == expected
    assert runtime.create_model(temperature=0)['temperature'] == 0
