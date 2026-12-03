import asyncio
import json

import httpx
import pytest
from fastapi.testclient import TestClient
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage
from langchain_openai import ChatOpenAI
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import Field

from app.agent import AgentClient
from app.auth import get_current_user
from app.business_store import business_store
from app.config import Settings
from app.main import create_app
from app.models import ModelConnectionSpec, ThinkingOptions
from app.runtime import AgentRuntime
from app.schemas import CurrentUser
from app.services import RunService


@pytest.fixture
def settings(monkeypatch):
    for key, value in {'agent_model': 'model-a', 'agent_models': (), 'agent_model_configs': (),
        'agent_backend': 'deepagents', 'subagents_enabled': False, 'sandbox_enabled': False,
        'openai_api_key': 'unit-test-key', 'openai_base_url': 'https://gateway.invalid/v1'}.items():
        monkeypatch.setattr(Settings, key, value)
    return Settings()


@pytest.mark.parametrize('stream', [False, True])
@pytest.mark.parametrize('custom_connection', [False, True])
@pytest.mark.parametrize('options,expected', [
    (None, {}),
    (ThinkingOptions(enable_thinking=True), {'enable_thinking': True}),
    (ThinkingOptions(enable_thinking=False), {'enable_thinking': False}),
    (ThinkingOptions(True, 'chat_template_kwargs'), {'chat_template_kwargs': {'enable_thinking': True}}),
    (ThinkingOptions(False, 'chat_template_kwargs'), {'chat_template_kwargs': {'enable_thinking': False}}),
])
def test_thinking_parameters_reach_actual_sdk_http_body(monkeypatch, settings, stream, options, expected, custom_connection):
    captured = []
    spec = None
    if custom_connection:
        spec = ModelConnectionSpec('custom-model', 'https://custom.invalid/v1', 'sk-caller-key')
        monkeypatch.setattr(settings, 'openai_api_key', None)
        monkeypatch.setattr(settings, 'openai_base_url', None)

    def handle(request):
        captured.append(json.loads(request.content))
        assert request.url.path == '/v1/chat/completions'
        assert request.headers['authorization'] == ('Bearer sk-caller-key' if custom_connection else 'Bearer unit-test-key')
        assert request.url.host == ('custom.invalid' if custom_connection else 'gateway.invalid')
        if stream:
            chunk = {'id': 'test', 'object': 'chat.completion.chunk', 'created': 1, 'model': 'model-a',
                     'choices': [{'index': 0, 'delta': {'role': 'assistant', 'content': 'ok'}, 'finish_reason': None}]}
            return httpx.Response(200, text=f'data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n',
                                  headers={'content-type': 'text/event-stream'})
        return httpx.Response(200, json={'id': 'test', 'object': 'chat.completion', 'created': 1, 'model': 'model-a',
            'choices': [{'index': 0, 'message': {'role': 'assistant', 'content': 'ok'}, 'finish_reason': 'stop'}]})

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        monkeypatch.setattr('langchain_openai.ChatOpenAI', lambda **kwargs: ChatOpenAI(http_client=client, **kwargs))
        model = AgentRuntime(settings).create_model(thinking_options=options, model_spec=spec)
        if stream:
            assert ''.join(chunk.content for chunk in model.stream('hello')) == 'ok'
        else:
            assert model.invoke('hello').content == 'ok'

    body = captured[0]
    actual = {key: body[key] for key in ('enable_thinking', 'chat_template_kwargs') if key in body}
    assert actual == expected
    assert 'extra_body' not in body  # SDK merges provider extensions into the wire body.
    assert 'api_key' not in body
    assert body['temperature'] == 0.2


@pytest.fixture
def client(monkeypatch, settings):
    monkeypatch.setattr(business_store, 'start_api_request_log', lambda **kwargs: None)
    app = create_app()
    app.dependency_overrides[get_current_user] = lambda: CurrentUser(
        user_id='u', username='alice', access_level=1, is_admin=False)
    client = TestClient(app)
    yield client
    client.close()


@pytest.mark.parametrize('path', ['/v1/runs', '/_ui/v1/runs'])
@pytest.mark.parametrize('stream', [False, True])
def test_api_options_are_isolated_per_turn_for_agent_and_guard(client, monkeypatch, settings, path, stream):
    captured = []
    monkeypatch.setattr('langchain_openai.ChatOpenAI', lambda **kwargs: kwargs)

    async def run(service, request):
        service._run_guard = object()
        await service.prepare_run(request)
        assert service.agent.thinking_options == service.model_guard.thinking_options
        captured.append(AgentRuntime(settings).create_model(thinking_options=service.agent.thinking_options))
        return {'run_id': 'r', 'user_id': 'u', 'thread_id': 'chat', 'message': 'ok',
                'status': 'running' if stream else 'completed'}

    async def validate(service, request):
        pass

    monkeypatch.setattr(RunService, 'run_json', run)
    monkeypatch.setattr(RunService, 'validate_thread_exists', validate)
    monkeypatch.setattr('app.api.runs.background_runs.submit', run)
    body = {'user_id': 'u', 'thread_id': 'chat', 'stream': stream, 'model': 'model-a',
            'content': [{'type': 'text', 'text': 'hello'}]}
    for parameters in ({'enable_thinking': True}, {'enable_thinking': False}, {}):
        response = client.post(path, json={**body, **parameters})
        assert response.status_code == (202 if stream else 200)
    assert captured[0]['extra_body'] == {'enable_thinking': True}
    assert captured[1]['extra_body'] == {'enable_thinking': False}
    assert 'extra_body' not in captured[2]


@pytest.mark.parametrize('parameters', [
    {'enable_thinking': 'false'}, {'enable_thinking': 1},
    {'thinking_parameter': 'invalid'},
    {'thinking_parameter': 'chat_template_kwargs'},
])
def test_invalid_options_are_rejected_before_execution(client, parameters):
    response = client.post('/v1/runs', json={'user_id': 'u', 'thread_id': 'chat', **parameters,
        'content': [{'type': 'text', 'text': 'hello'}]})
    assert response.status_code == 422


class RecordingModel(FakeMessagesListChatModel):
    received: list[list] = Field(default_factory=list)

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, **kwargs):
        self.received.append(list(messages))
        return super()._generate(messages, **kwargs)


@pytest.mark.parametrize('stream', [False, True])
def test_changing_thinking_preserves_context_and_default_graph(monkeypatch, settings, stream):
    runtime = AgentRuntime(settings)
    runtime.checkpointer = InMemorySaver()
    enabled = RecordingModel(responses=[AIMessage(content='enabled')])
    disabled = RecordingModel(responses=[AIMessage(content='disabled')])
    default = RecordingModel(responses=[AIMessage(content='default')])

    def create(**kwargs):
        thinking = kwargs.get('extra_body', {}).get('enable_thinking')
        return default if thinking is None else enabled if thinking else disabled

    monkeypatch.setattr('langchain_openai.ChatOpenAI', create)
    monkeypatch.setattr('app.runtime.get_agent_tools', lambda skills: [])
    monkeypatch.setattr('app.agent.runtime', runtime)
    original = runtime.get_agent([])
    client = AgentClient(settings)

    async def invoke(text):
        messages = [{'role': 'user', 'content': text}]
        if stream:
            events = [event async for event in client.astream_events(messages, 'u', 'chat', 1, [])]
            return ''.join(event['text'] for event in events if event['type'] == 'text')
        return (await client.ainvoke(messages, 'u', 'chat', 1, []))['message']

    async def run():
        client.thinking_options = ThinkingOptions(enable_thinking=False)
        assert await invoke('first question') == 'disabled'
        client.thinking_options = ThinkingOptions(enable_thinking=True)
        assert await invoke('next question') == 'enabled'

    asyncio.run(run())
    assert 'first question' in [message.text for message in enabled.received[0]]
    assert 'disabled' in [message.text for message in enabled.received[0]]
    assert runtime.get_agent([]) is original
    assert len(runtime._agents_by_skill_set) == 1


def test_guard_receives_this_turns_model_and_thinking_parameters(monkeypatch, settings):
    monkeypatch.setattr(Settings, 'model_guard_enabled', True)
    captured = []

    class GuardModel:
        def invoke(self, messages):
            return '{"action":"allow"}'

    def create(**kwargs):
        captured.append(kwargs)
        return GuardModel()

    monkeypatch.setattr('langchain_openai.ChatOpenAI', create)
    monkeypatch.setattr('app.runtime.runtime', AgentRuntime(settings))
    from app.schemas import RunRequest
    service = RunService()
    service._run_guard = object()

    async def run():
        request = RunRequest(user_id='u', thread_id='chat', model='model-a', enable_thinking=False,
                             content=[{'type': 'text', 'text': 'hello'}])
        await service.prepare_run(request)
        return await service.model_guard.check([{'type': 'text', 'text': 'hello'}])

    assert asyncio.run(run())['blocked'] is False
    assert captured[0]['model'] == 'model-a'
    assert captured[0]['extra_body'] == {'enable_thinking': False}
    assert captured[0]['temperature'] == 0
