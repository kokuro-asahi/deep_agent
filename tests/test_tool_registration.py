from types import SimpleNamespace

import pytest

from app import tools
from app.runtime import AgentRuntime


@pytest.mark.parametrize("image", [False, True])
@pytest.mark.parametrize("video", [False, True])
def test_media_tool_registration(monkeypatch, image, video):
    settings = SimpleNamespace(image_generation_enabled=image, video_generation_enabled=video)
    monkeypatch.setattr(tools, "get_settings", lambda: settings)
    runtime = AgentRuntime(settings)
    monkeypatch.setattr(runtime, "create_model", lambda: object())
    monkeypatch.setattr(runtime, "create_summary_middleware", lambda model, backend: object())
    expected = {"get_current_time", "bocha_search"}
    if image:
        expected.add("generate_image")
    child = runtime.deep_agent_kwargs(child=True)
    assert {tool.__name__ for tool in child["tools"]} == expected
    if video:
        expected.update({"submit_image_video", "submit_audio_video", "get_video_status", "download_video"})
    assert {tool.__name__ for tool in runtime.deep_agent_kwargs()["tools"]} == expected


def test_skill_cannot_restore_disabled_tool(monkeypatch):
    monkeypatch.setattr(tools, "get_settings", lambda: SimpleNamespace())
    monkeypatch.setattr(tools.skill_tool_registry, "tools_for", lambda ids: [tools.generate_image])
    with pytest.raises(RuntimeError, match="generate_image"):
        tools.get_agent_tools(("example",))
