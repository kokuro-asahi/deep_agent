import asyncio
import json
from io import BytesIO
from types import SimpleNamespace

import pytest
from deepagents import create_deep_agent
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import Field

from app.agent import AgentClient
from app.model_messages import model_messages
from app.runtime import AgentRuntime
from app.schemas import RunRequest


class PlanningModel(FakeMessagesListChatModel):
    received: list = Field(default_factory=list)

    def bind_tools(self, tools, **kwargs):
        assert 'write_todos' in {tool.name for tool in tools}
        return self

    def _generate(self, messages, **kwargs):
        assert messages[0].type == 'system'
        assert all(message.type != 'system' for message in messages[1:])
        assert '美术指导' in messages[0].text
        assert 'write_todos' in messages[0].text
        assert '不要等到最终交付时集中更新' in messages[0].text
        self.received.append(messages)
        return super()._generate(messages, **kwargs)


@pytest.mark.parametrize('stream', [False, True])
def test_planning_preserves_role_prompt_and_checkpoint(monkeypatch, stream):
    def model_usage(cached_tokens):
        return {"input_tokens": 20, "output_tokens": 4, "total_tokens": 24,
                "input_token_details": {"cache_read": cached_tokens}}

    def update(status, call_id, cached_tokens):
        return AIMessage(content='', tool_calls=[{
            'name': 'write_todos', 'args': {'todos': [{'content': '整理创作方案', 'status': status}]},
            'id': call_id,
        }], usage_metadata=model_usage(cached_tokens))

    model = PlanningModel(responses=[
        update('in_progress', 'plan-1', 7),
        update('completed', 'plan-2', 11),
        AIMessage(content='这是创作方案', usage_metadata=model_usage(0)),
        AIMessage(content='继续整理', usage_metadata=model_usage(0)),
    ])
    runtime = AgentRuntime(SimpleNamespace())
    runtime.checkpointer = InMemorySaver()
    monkeypatch.setattr(runtime, 'create_model', lambda: model)
    kwargs = runtime.deep_agent_kwargs()
    assert [middleware.name for middleware in kwargs['middleware']] == [
        'RunCancellationMiddleware', 'RolePromptMiddleware', 'TodoListMiddleware', 'BochaSearchErrorMiddleware',
        'ExecutionMiddleware', 'SummarizationMiddleware', 'OutputGuardMiddleware',
    ]
    graph = create_deep_agent(**kwargs)
    monkeypatch.setattr(runtime, 'get_agent', lambda skills: graph)
    monkeypatch.setattr('app.agent.runtime', runtime)
    client = AgentClient(SimpleNamespace(agent_backend='deepagents', max_tool_calls=50))
    messages = model_messages(None, '你是美术指导。', [{'type': 'text', 'text': '请制定创作方案'}])
    timings = []

    async def save_timings(rows):
        timings.extend(rows)

    monkeypatch.setattr('app.run_timing.save_timings', save_timings)

    async def run():
        if stream:
            events = [event async for event in client.astream_events(messages, 'user', 'thread', 1, [])]
            assert [event['todos'][0]['status'] for event in events if event['type'] == 'plan'] == ['in_progress', 'completed']
            assert ''.join(event['text'] for event in events if event['type'] == 'text') == '这是创作方案'
            first_usage = next(event['usage'] for event in events if event['type'] == 'usage_total')
        else:
            result = await client.ainvoke(messages, 'user', 'thread', 1, [])
            assert result['message'] == '这是创作方案'
            assert result['todos'] == [{'content': '整理创作方案', 'status': 'completed'}]
            first_usage = result['usage']
        checkpoint = runtime.checkpointer.get_tuple(runtime.config("user", "thread", 1))
        progress = checkpoint.checkpoint["channel_values"]["task_progress"]
        assert "请制定创作方案" in progress["goal"] and progress["calls_since_progress"] == 0
        assert first_usage == {'input_tokens': 60, 'output_tokens': 12, 'total_tokens': 72, 'cached_input_tokens': 18}

        followup = model_messages(None, '你是美术指导。', [{'type': 'text', 'text': '继续'}])
        if stream:
            events = [event async for event in client.astream_events(followup, 'user', 'thread', 1, [])]
            followup_usage = next(event['usage'] for event in events if event['type'] == 'usage_total')
        else:
            followup_usage = (await client.ainvoke(followup, 'user', 'thread', 1, []))['usage']
        assert followup_usage == {'input_tokens': 20, 'output_tokens': 4, 'total_tokens': 24, 'cached_input_tokens': 0}

    asyncio.run(run())
    prompts = [messages[0].text for messages in model.received]
    assert all("请制定创作方案" in prompt for prompt in prompts[:3])
    assert "in_progress 共1项" in prompts[1]
    assert "completed 共1项" in prompts[2] and "in_progress 共1项" not in prompts[2]
    assert "请制定创作方案" not in prompts[3]
    assert sum(row[1] == 'model.call' for row in timings) == 4
    assert [(row[4]['tool_call_id'], row[2]) for row in timings if row[1] == 'tool.execution'] == [
        ('plan-1', 'completed'), ('plan-2', 'completed'),
    ]
    assert '整理创作方案' not in str(timings)
    assert runtime.get_todos('user', 'thread', 1) == [{'content': '整理创作方案', 'status': 'completed'}]
    assert runtime.get_todos('another-user', 'thread', 1) == []
    assert runtime.get_todos('user', 'thread', 2) == []


def test_bocha_timeout_is_reported_to_model_and_run_can_continue(monkeypatch):
    from app.tool_sse import tool_trace_sse_event

    class SearchModel(FakeMessagesListChatModel):
        def bind_tools(self, tools, **kwargs):
            return self

        def _generate(self, messages, **kwargs):
            if self.i == 1:
                tool_statuses = {m.tool_call_id: m.status for m in messages if m.type == 'tool'}
                assert tool_statuses == {'slow-search': 'error', 'fast-search': 'success'}
            return super()._generate(messages, **kwargs)

    attempts = []

    def urlopen(request, timeout):
        query = json.loads(request.data)['query']
        attempts.append(query)
        if query == '慢查询':
            raise TimeoutError()
        return BytesIO(b'{}')

    model = SearchModel(responses=[
        AIMessage(content='', tool_calls=[
            {'name': 'bocha_search', 'args': {'query': '慢查询'}, 'id': 'slow-search'},
            {'name': 'bocha_search', 'args': {'query': '快查询'}, 'id': 'fast-search'},
        ]),
        AIMessage(content='根据已取得的资料继续。'),
    ])
    runtime = AgentRuntime(SimpleNamespace())
    monkeypatch.setattr(runtime, 'create_model', lambda: model)
    graph = create_deep_agent(**runtime.deep_agent_kwargs())
    monkeypatch.setattr(runtime, 'get_agent', lambda skills: graph)
    monkeypatch.setattr('app.agent.runtime', runtime)
    monkeypatch.setattr('app.tools.get_settings', lambda: SimpleNamespace(bocha_api_key='test', bocha_api_url='https://search.example'))
    monkeypatch.setattr('app.tools.urlopen', urlopen)
    monkeypatch.setattr('app.retry.sleep', lambda delay: None)
    monkeypatch.setattr('app.tools.log_agent_event', lambda **kwargs: None)
    client = AgentClient(SimpleNamespace(agent_backend='deepagents', max_tool_calls=50))

    async def collect():
        messages = [{'role': 'user', 'content': '请搜索资料'}]
        return [event async for event in client.astream_events(messages, 'user', 'thread', 1, [])]

    events = asyncio.run(collect())
    tool_events = [tool_trace_sse_event('run', event['message']) for event in events if event['type'] == 'trace']
    assert any(name == 'tool.call.failed' and data['tool_call_id'] == 'slow-search' for name, data in tool_events)
    assert ''.join(event['text'] for event in events if event['type'] == 'text') == '根据已取得的资料继续。'
    assert attempts.count('慢查询') == 3
    assert attempts.count('快查询') == 1


def test_history_restores_plan_and_terminal_run_status(monkeypatch):
    from app.services import RunService, business_store, runtime

    monkeypatch.setattr(business_store, 'get_thread', lambda *args: {'context_version': 2})
    monkeypatch.setattr(business_store, 'paged_conversations', lambda *args: ([], 0))
    monkeypatch.setattr('app.run_events.run_event_store.latest_run', lambda *args: {'run_id': 'run', 'status': 'completed'})

    def get_todos(user_id, thread_id, context_version):
        assert (user_id, thread_id, context_version) == ('user', 'thread', 2)
        return [{'content': '整理方案', 'status': 'in_progress'}]

    monkeypatch.setattr(runtime, 'get_todos', get_todos)
    result = asyncio.run(RunService().messages('user', 'thread', 1, 100))
    assert result.run_status == 'completed'
    assert result.todos[0].status == 'in_progress'


@pytest.mark.parametrize('fail', [False, True])
def test_run_service_forwards_plan_and_preserves_it_on_termination(monkeypatch, fail):
    from app.services import RunService, business_store

    todos = [{'content': '整理方案', 'status': 'in_progress'}]
    usage = {'input_tokens': 2048, 'output_tokens': 10, 'total_tokens': 2058, 'cached_input_tokens': 1024}
    persisted_usage = []
    timings = []
    monkeypatch.setattr(business_store, 'get_or_create_thread', lambda *args: {'thread_id': 'thread', 'context_version': 1})
    monkeypatch.setattr('app.services.log_agent_event', lambda **kwargs: None)

    async def db_event(name, operation, *args, **kwargs):
        if name == 'next_sequence':
            return 1
        if name == 'fail_run':
            persisted_usage.append(args[-1])
            return {'code': 'AGENT_RUN_FAILED', 'message': 'test failure', 'retryable': False}
        if name == 'complete_run':
            persisted_usage.append(args[-1])

    async def attach(*args):
        return None

    async def guard(*args):
        return {'blocked': False, 'action': 'allow'}

    async def save_timings(rows):
        timings.extend(rows)

    async def stream(*args):
        yield {'type': 'plan', 'todos': todos}
        yield {'type': 'usage', 'usage': usage}
        if fail:
            raise RuntimeError('test failure')
        yield {'type': 'text', 'text': '这是创作方案'}

    monkeypatch.setattr('app.services._db_event', db_event)
    monkeypatch.setattr('app.services._attach_request_context', attach)
    monkeypatch.setattr('app.services.save_timings', save_timings)
    service = RunService()
    service._run_guard = SimpleNamespace(thread={'thread_id': 'thread', 'context_version': 1}, run_id='test-run')

    async def no_db(*args):
        pass

    monkeypatch.setattr(service, 'prepare_run', no_db)
    monkeypatch.setattr(service, 'sync_sandbox', no_db)
    monkeypatch.setattr(service, 'finish_run', no_db)
    service.agent = SimpleNamespace(astream_events=stream)
    service.model_guard = SimpleNamespace(check=guard)
    request = RunRequest(user_id='user', agent_role='art_director', content=[{'type': 'text', 'text': '请制定创作方案'}])

    async def collect():
        return [event async for event in service.run_stream(request)]

    events = asyncio.run(collect())
    plan = next(data for event, data in events if event == 'plan.updated')
    assert plan['thread_id'] == 'thread'
    assert plan['todos'] == todos
    assert events[-1][0] == ('run.failed' if fail else 'run.completed')
    assert events[-1][1]['todos'] == todos
    assert events[-1][1]['usage'] == usage
    assert persisted_usage == [usage]
    assert [(entry[1], entry[2]) for entry in timings] == (
        [('plan.step', 'failed'), ('run.execution', 'failed')] if fail else
        [('run.first_text', 'completed'), ('plan.step', 'interrupted'), ('run.execution', 'completed')]
    )
