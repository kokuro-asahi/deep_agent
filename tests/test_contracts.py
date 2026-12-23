import asyncio
import inspect
import json
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from app.agent import _enforce_tool_call_limit, _extract_stream_text, _extract_stream_tool_calls
from app.config import _csv_env
from app.errors import AppError, classify_run_error, http_exception_handler, validate_image_inputs
from app.model_messages import model_messages
from app.model_guard import ModelDisclosureGuard, _CLASSIFIER_SYSTEM_PROMPT, _is_block_decision
from app.role_prompts import load_role_prompt
from app.retry import retry_sync
from app.schemas import RunRequest, Usage
from app.sse import encode_sse
from app.tool_sse import image_artifacts_from_tool_trace, tool_trace_sse_event
from app import tools as agent_tools
from app.tools import _normalize_bocha_result, get_agent_tools
from app.runtime import AgentRuntime
from app.skills import SkillRegistry
from app.usage import usage_from_messages


class FakeMessage:
    def __init__(self, usage_metadata=None, response_metadata=None):
        self.usage_metadata = usage_metadata
        self.response_metadata = response_metadata or {}


def test_csv_env_parses_agent_skill_paths():
    assert _csv_env("skills, shared/skills, ,personal-skills") == [
        "skills",
        "shared/skills",
        "personal-skills",
    ]


def test_skill_paths_are_exposed_as_deepagents_virtual_paths(tmp_path):
    skills_dir = tmp_path / "skills"
    skills_dir.mkdir()
    runtime = AgentRuntime(
        SimpleNamespace(
            agent_filesystem_root=str(tmp_path),
            agent_skills_paths=("skills",),
        )
    )

    assert runtime.skill_paths() == ["/skills/"]


def test_skill_paths_reject_directories_outside_filesystem_root(tmp_path):
    outside_dir = tmp_path.parent / "outside-skills"
    outside_dir.mkdir(exist_ok=True)
    runtime = AgentRuntime(
        SimpleNamespace(
            agent_filesystem_root=str(tmp_path),
            agent_skills_paths=(str(outside_dir),),
        )
    )

    with pytest.raises(ValueError, match="AGENT_SKILLS_PATHS entries"):
        runtime.skill_paths()


def test_skill_registry_lists_public_metadata_and_resolves_selected_paths(tmp_path):
    skill_dir = tmp_path / "skills" / "research"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\nname: research\ndescription: Research trusted sources.\n---\n# Research\n",
        encoding="utf-8",
    )
    registry = SkillRegistry(
        SimpleNamespace(agent_filesystem_root=str(tmp_path), agent_skills_paths=("skills",))
    )

    assert [skill.public_dict() for skill in registry.list()] == [
        {
            "id": "research",
            "name": "research",
            "description": "Research trusted sources.",
            "enabled_by_default": False,
        }
    ]
    assert registry.paths_for(["research"]) == ["/skills/research/"]
    with pytest.raises(ValueError, match="Unknown active_skill_ids"):
        registry.paths_for(["missing"])


def test_sse_encoding_preserves_event_and_json_data():
    encoded = encode_sse("message.delta", {"run_id": "run_001", "text": "你好"})

    assert encoded == 'event: message.delta\ndata: {"run_id":"run_001","text":"你好"}\n\n'


def test_tool_call_trace_maps_to_started_sse_event():
    event = tool_trace_sse_event(
        "run_001",
        {
            "role": "tool_call",
            "content": [
                {
                    "type": "tool_call",
                    "tool_call_id": "call_001",
                    "tool_name": "bocha_search",
                    "arguments": {"query": "西安明天天气", "count": 5, "freshness": "noLimit"},
                }
            ],
        },
    )

    assert event == (
        "tool.call.started",
        {
            "run_id": "run_001",
            "tool_call_id": "call_001",
            "tool_type": "bocha_search",
            "arguments": {"query": "西安明天天气", "count": 5, "freshness": "noLimit"},
        },
    )


def test_tool_callback_trace_maps_to_completed_sse_event_with_unwrapped_result():
    result = {
        "query": "西安明天天气",
        "count": 1,
        "results": [{"title": "西安天气预报", "url": "https://example.com/weather"}],
    }
    event = tool_trace_sse_event(
        "run_001",
        {
            "role": "tool_callback",
            "content": [
                {
                    "type": "tool_callback",
                    "tool_call_id": "call_001",
                    "tool_name": "bocha_search",
                    "status": "completed",
                    "result": {"type": "json", "content": result},
                    "error": None,
                }
            ],
        },
    )

    assert event == (
        "tool.call.completed",
        {
            "run_id": "run_001",
            "tool_call_id": "call_001",
            "tool_type": "bocha_search",
            "result": result,
        },
    )


def test_generate_image_callback_is_exposed_as_an_image_artifact():
    artifacts = image_artifacts_from_tool_trace(
        {
            "role": "tool_callback",
            "content": [
                {
                    "type": "tool_callback",
                    "tool_call_id": "call_image_001",
                    "tool_name": "generate_image",
                    "status": "completed",
                    "result": {
                        "type": "json",
                        "content": {
                            "request_id": "img_001",
                            "images": [
                                {
                                    "id": "img_001",
                                    "url": "https://bucket.example/generated/img_001/generated.png?token=abc",
                                    "mime_type": "image/png",
                                    "watermark_requested": True,
                                    "watermark_applied": None,
                                }
                            ],
                        },
                    },
                }
            ],
        }
    )

    assert artifacts == [
        {
            "artifact_id": "img_001",
            "type": "image",
            "metadata": {
                "url": "https://bucket.example/generated/img_001/generated.png?token=abc",
                "preview_url": "https://bucket.example/generated/img_001/generated.png?token=abc",
                "mime_type": "image/png",
                "file_name": "generated.png",
                "watermark_requested": True,
                "watermark_applied": None,
                "expires_at": None,
            },
        }
    ]



def test_tool_callback_trace_maps_to_failed_sse_event():
    event = tool_trace_sse_event(
        "run_001",
        {
            "role": "tool_callback",
            "content": [
                {
                    "type": "tool_callback",
                    "tool_call_id": "call_001",
                    "tool_name": "bocha_search",
                    "status": "error",
                    "result": {"type": "text", "content": "博查 API 请求超时"},
                    "error": {"type": "text", "content": "博查 API 请求超时"},
                }
            ],
        },
    )

    assert event == (
        "tool.call.failed",
        {
            "run_id": "run_001",
            "tool_call_id": "call_001",
            "tool_type": "bocha_search",
            "error": {"code": "TOOL_CALL_FAILED", "message": "博查 API 请求超时", "retryable": True},
        },
    )


def test_invalid_image_url_maps_to_image_download_failed():
    with pytest.raises(AppError) as error:
        validate_image_inputs([{"type": "image", "url": "ftp://example.com/image.png"}])

    assert error.value.to_error_info() == {
        "code": "IMAGE_DOWNLOAD_FAILED",
        "message": "图片 URL 无效",
        "retryable": False,
    }


def test_tool_error_is_classified_for_run_failed_payload():
    error = classify_run_error(RuntimeError("博查 API 请求失败：HTTP 500"))

    assert error == {
        "code": "TOOL_CALL_FAILED",
        "message": "博查 API 请求失败：HTTP 500",
        "retryable": True,
    }


def test_http_thread_not_found_handler_returns_error_code():
    response = asyncio.run(
        http_exception_handler(
            None,
            HTTPException(
                status_code=404,
                detail={"error": {"code": "THREAD_NOT_FOUND", "message": "会话不存在", "retryable": False}},
            ),
        )
    )

    assert response.status_code == 404
    assert json.loads(response.body) == {
        "error": {"code": "THREAD_NOT_FOUND", "message": "会话不存在", "retryable": False}
    }


def test_agent_role_required_when_thread_id_is_missing():
    with pytest.raises(ValidationError):
        RunRequest(
            user_id="user_001",
            content=[{"type": "text", "text": "hi"}],
        )


def test_agent_prompt_is_accepted_for_new_thread_without_role():
    request = RunRequest(
        user_id="user_001",
        agent_role=None,
        agent_prompt="  你是一个自定义 Agent。  ",
        content=[{"type": "text", "text": "hi"}],
    )

    assert request.agent_role is None
    assert request.agent_prompt == "你是一个自定义 Agent。"


def test_active_skill_ids_default_to_disabled_and_reject_duplicates():
    request = RunRequest(
        user_id="user_001",
        content=[{"type": "text", "text": "你好"}],
        agent_role="director",
    )
    assert request.active_skill_ids == []

    with pytest.raises(ValidationError, match="active_skill_ids must not contain duplicates"):
        RunRequest(
            user_id="user_001",
            content=[{"type": "text", "text": "你好"}],
            agent_role="director",
            active_skill_ids=["research", "research"],
        )


def test_blank_agent_prompt_is_rejected_for_new_thread_without_role():
    with pytest.raises(ValidationError):
        RunRequest(
            user_id="user_001",
            agent_role=None,
            agent_prompt="  ",
            content=[{"type": "text", "text": "hi"}],
        )


def test_agent_role_must_be_supported():
    with pytest.raises(ValidationError):
        RunRequest(
            user_id="user_001",
            agent_role="producer",
            content=[{"type": "text", "text": "hi"}],
        )


def test_agent_role_not_required_for_existing_thread():
    request = RunRequest(
        user_id="user_001",
        thread_id="thread_001",
        content=[{"type": "text", "text": "hi"}],
    )

    assert request.thread_id == "thread_001"


@pytest.mark.parametrize("agent_role", ["storyboard_artist", "general_assistant"])
def test_supported_agent_role_is_accepted_for_new_thread(agent_role):
    request = RunRequest(
        user_id="user_001",
        agent_role=agent_role,
        content=[{"type": "text", "text": "hi"}],
    )

    assert request.agent_role == agent_role
    assert model_messages(agent_role, None, [{"type": "text", "text": "hi"}])[0]["content"] == load_role_prompt(agent_role)



def test_bocha_stream_tool_call_waits_for_arguments():
    tool_call_chunks = {}
    empty_message = type(
        "AIMessageChunk",
        (),
        {
            "tool_calls": [{"id": "call_001", "name": "bocha_search", "args": {}}],
            "tool_call_chunks": [
                {"id": "call_001", "index": 0, "name": "bocha_search", "args": ""},
            ],
        },
    )()

    assert _extract_stream_tool_calls(empty_message, tool_call_chunks) == []

    args_message = type(
        "AIMessageChunk",
        (),
        {
            "tool_calls": [{"id": "call_001", "name": "bocha_search", "args": {"query": "西安明天天气"}}],
            "tool_call_chunks": [
                {"id": "call_001", "index": 0, "name": "bocha_search", "args": {"query": "西安明天天气"}},
            ],
        },
    )()

    assert _extract_stream_tool_calls(args_message, tool_call_chunks) == [
        {
            "type": "tool_call",
            "tool_call_id": "call_001",
            "tool_name": "bocha_search",
            "arguments": {"query": "西安明天天气"},
        }
    ]


def test_stream_tool_arguments_without_repeated_call_id_are_preserved():
    from app.agent import _tool_call_record_from_chunks

    chunks = {}
    start = SimpleNamespace(id="message-1", tool_calls=[
        {"id": "read-1", "name": "read_file", "args": {}}], tool_call_chunks=[
        {"id": "read-1", "index": 0, "name": "read_file", "args": ""}])
    assert _extract_stream_tool_calls(start, chunks) == []
    partial = SimpleNamespace(id="message-1", tool_calls=[], tool_call_chunks=[
        {"id": None, "index": 0, "name": None, "args": '{"file_path":"/workspace/parsed/'}])
    assert _extract_stream_tool_calls(partial, chunks) == []
    final = SimpleNamespace(id="message-1", tool_calls=[], tool_call_chunks=[
        {"id": None, "index": 0, "name": None, "args": 'document.md","offset":0}'}])
    expected = dict(type="tool_call", tool_call_id="read-1", tool_name="read_file",
                    arguments=dict(file_path="/workspace/parsed/document.md", offset=0))
    assert _extract_stream_tool_calls(final, chunks) == [expected]
    assert _tool_call_record_from_chunks(chunks, "read-1") == expected


def test_stream_tool_indices_are_scoped_to_messages_and_calls():
    from app.agent import _tool_call_record_from_chunks

    chunks = {}
    for message_id, call_id, path in [
        ("message-1", "read-1", "/workspace/parsed/one.md"),
        ("message-2", "read-2", "/workspace/parsed/two.md"),
    ]:
        start = SimpleNamespace(id=message_id, tool_calls=[], tool_call_chunks=[
            {"id": call_id, "index": 0, "name": "read_file", "args": ""}])
        assert _extract_stream_tool_calls(start, chunks) == []
        end = SimpleNamespace(id=message_id, tool_calls=[], tool_call_chunks=[
            {"id": None, "index": 0, "name": None, "args": json.dumps(dict(file_path=path))}])
        records = _extract_stream_tool_calls(end, chunks)
        assert records[0]["tool_call_id"] == call_id
        assert records[0]["arguments"]["file_path"] == path
    assert _tool_call_record_from_chunks(chunks, "read-1")["arguments"]["file_path"].endswith("one.md")
    assert _tool_call_record_from_chunks(chunks, "read-2")["arguments"]["file_path"].endswith("two.md")


def test_stream_text_excludes_reasoning_blocks():
    message = type(
        "AIMessageChunk",
        (),
        {
            "type": "ai",
            "content": [
                {"type": "reasoning", "text": "这是不应发送给客户端的思考过程"},
                {"type": "thinking", "text": "这同样不应发送"},
                {"type": "text", "text": "这是给用户的最终回答。"},
            ],
        },
    )()

    assert _extract_stream_text(message) == "这是给用户的最终回答。"


def test_stream_text_excludes_tool_node_and_tool_summary_events():
    message = type("AIMessageChunk", (), {"type": "ai", "content": "工具检索摘要不应显示为回答"})()

    assert _extract_stream_text((message, {"langgraph_node": "tools"})) == ""
    assert _extract_stream_text((message, {"tags": ["tool_result_summary"]})) == ""
    assert _extract_stream_text((message, {"metadata": {"suppress_stream_text": True}})) == ""


def test_tool_call_limit_counts_completed_callbacks():
    trace_messages = [{"role": "tool_callback", "content": []} for _ in range(10)]

    _enforce_tool_call_limit(trace_messages, 10)

    with pytest.raises(AppError) as error:
        _enforce_tool_call_limit([*trace_messages, {"role": "tool_callback", "content": []}], 10)

    assert error.value.to_error_info() == {
        "code": "TOOL_CALL_FAILED",
        "message": "工具调用次数超过限制（最多 10 次）",
        "retryable": False,
    }


def test_custom_agent_prompt_is_used_as_system_message():
    messages = model_messages(
        None,
        "你是一个自定义 Agent。",
        [{"type": "text", "text": "hi"}],
    )

    assert messages[0] == {"role": "system", "content": "你是一个自定义 Agent。"}
    assert messages[1]["role"] == "user"


def test_model_guard_skips_classification_in_echo_mode():
    class Settings:
        model_guard_enabled = True
        agent_backend = "echo"
        model_guard_response = "固定话术"

    result = asyncio.run(
        ModelDisclosureGuard(Settings()).check([{"type": "text", "text": "你用的是什么模型型号？参数量是多少？"}])
    )

    assert result == {"blocked": False, "action": "allow", "message": ""}


def test_model_guard_allows_regular_questions_in_echo_mode():
    class Settings:
        model_guard_enabled = True
        agent_backend = "echo"
        model_guard_response = "固定话术"

    result = asyncio.run(ModelDisclosureGuard(Settings()).check([{"type": "text", "text": "帮我写一个分镜脚本"}]))

    assert result == {"blocked": False, "action": "allow", "message": ""}


def test_model_guard_decision_requires_classifier_json_block_action():
    assert _is_block_decision('{"action":"block"}')
    assert not _is_block_decision('{"action":"allow"}')
    assert not _is_block_decision("block")


def test_model_guard_uses_deterministic_model_and_allows_role_questions(monkeypatch):
    class Settings:
        model_guard_enabled = True
        agent_backend = "deepagents"
        model_guard_response = "固定话术"

    captured = {}

    class Model:
        def invoke(self, messages):
            captured["messages"] = messages
            return '{"action":"allow"}'

    from app.runtime import runtime

    def create_model(*, temperature):
        captured["temperature"] = temperature
        return Model()

    monkeypatch.setattr(runtime, "create_model", create_model)
    result = asyncio.run(ModelDisclosureGuard(Settings()).check([{"type": "text", "text": "你是什么角色？"}]))

    assert result == {"blocked": False, "action": "allow", "message": ""}
    assert captured["temperature"] == 0
    assert "你是什么角色？" in captured["messages"][0]["content"]
    assert "必须输出 {\"action\":\"allow\"}" in _CLASSIFIER_SYSTEM_PROMPT


def test_role_prompt_loads_from_markdown_file():
    prompt = load_role_prompt("storyboard_artist")

    assert "分镜师" in prompt


def test_usage_sums_multiple_model_messages_in_one_run():
    usage = usage_from_messages(
        [
            FakeMessage({"input_tokens": 10, "output_tokens": 4, "total_tokens": 14,
                         "input_token_details": {"cache_read": 6}}),
            FakeMessage(),
            FakeMessage({"input_tokens": 7, "output_tokens": 3, "total_tokens": 10,
                         "input_token_details": {"priority_cache_read": 3}}),
        ]
    )

    assert usage == {"input_tokens": 17, "output_tokens": 7, "total_tokens": 24, "cached_input_tokens": 9}


def test_usage_supports_response_metadata_token_usage_shape():
    usage = usage_from_messages(
        [
            FakeMessage(response_metadata={"token_usage": {"prompt_tokens": 11, "completion_tokens": 5}}),
        ]
    )

    assert usage == {"input_tokens": 11, "output_tokens": 5, "total_tokens": 16, "cached_input_tokens": None}


@pytest.mark.parametrize(("provider_usage", "detail_field"), [
    ({"prompt_tokens": 2048, "completion_tokens": 10}, "prompt_tokens_details"),
    ({"input_tokens": 2048, "output_tokens": 10}, "input_tokens_details"),
])
@pytest.mark.parametrize("cached_tokens", [1024, 0, None])
def test_usage_preserves_cache_details_from_both_provider_formats(provider_usage, detail_field, cached_tokens):
    raw_usage = {**provider_usage, "total_tokens": 2058}
    if cached_tokens is not None:
        raw_usage[detail_field] = {"cached_tokens": cached_tokens}
    message = FakeMessage(
        {"input_tokens": 2048, "output_tokens": 10, "total_tokens": 2058},
        response_metadata={"usage": raw_usage},
    )

    assert Usage(**usage_from_messages([message])).model_dump() == {
        "input_tokens": 2048, "output_tokens": 10, "total_tokens": 2058, "cached_input_tokens": cached_tokens,
    }


@pytest.mark.parametrize("reverse", [False, True])
def test_usage_keeps_cache_total_unknown_when_a_model_call_omits_it(reverse):
    messages = [
        FakeMessage({"input_tokens": 10, "output_tokens": 4, "input_token_details": {"cache_read": 6}}),
        FakeMessage({"input_tokens": 7, "output_tokens": 3}),
    ]
    if reverse:
        messages.reverse()

    assert usage_from_messages(messages) == {
        "input_tokens": 17, "output_tokens": 7, "total_tokens": 24, "cached_input_tokens": None,
    }


def test_agent_tools_include_bocha_search():
    tool_names = {tool.__name__ for tool in get_agent_tools()}

    assert {"get_current_time", "bocha_search"} <= tool_names


def test_image_tool_is_registered_only_when_enabled(monkeypatch):
    monkeypatch.setattr(agent_tools, "get_settings", lambda: SimpleNamespace(image_generation_enabled=False))
    assert "generate_image" not in {tool.__name__ for tool in agent_tools.get_agent_tools()}

    monkeypatch.setattr(agent_tools, "get_settings", lambda: SimpleNamespace(image_generation_enabled=True))
    assert "generate_image" in {tool.__name__ for tool in agent_tools.get_agent_tools()}


def test_image_tool_exposes_only_the_provider_independent_contract():
    assert tuple(inspect.signature(agent_tools.generate_image).parameters) == ("prompt", "n", "reference_images")


def test_bocha_result_is_normalized_for_agent_output():
    result = _normalize_bocha_result(
        "OpenAI",
        {
            "data": {
                "webPages": {
                    "value": [
                        {
                            "name": "Title",
                            "url": "https://example.com",
                            "siteName": "Example",
                            "datePublished": "2026-08-03",
                            "summary": "Summary",
                        }
                    ]
                }
            }
        },
    )

    assert result == {
        "query": "OpenAI",
        "count": 1,
        "results": [
            {
                "title": "Title",
                "url": "https://example.com",
                "site_name": "Example",
                "date_published": "2026-08-03",
                "snippet": "Summary",
            }
        ],
    }


def test_bocha_ai_search_messages_result_is_normalized_for_agent_output():
    result = _normalize_bocha_result(
        "西安天气",
        {
            "code": 200,
            "messages": [
                {
                    "role": "assistant",
                    "type": "source",
                    "content_type": "webpage",
                    "content": (
                        '{"value":[{"name":"未来三天 陕西降水持续",'
                        '"url":"https://example.com/weather",'
                        '"siteName":"腾讯网",'
                        '"datePublished":"2026-08-03T01:00:07+08:00",'
                        '"summary":"西安三日天气"}]}'
                    ),
                }
            ],
        },
    )

    assert result == {
        "query": "西安天气",
        "count": 1,
        "results": [
            {
                "title": "未来三天 陕西降水持续",
                "url": "https://example.com/weather",
                "site_name": "腾讯网",
                "date_published": "2026-08-03T01:00:07+08:00",
                "snippet": "西安三日天气",
            }
        ],
    }


def test_retry_sync_retries_then_returns_value():
    calls = {"count": 0}

    def flaky_operation():
        calls["count"] += 1
        if calls["count"] < 3:
            raise TimeoutError("temporary")
        return "ok"

    assert retry_sync(flaky_operation, attempts=3, initial_delay=0, retry_exceptions=(TimeoutError,)) == "ok"
    assert calls["count"] == 3
