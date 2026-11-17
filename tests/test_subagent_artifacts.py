import pytest

from app.tool_sse import artifacts_from_tool_trace


@pytest.mark.parametrize("status", ["completed", "failed", "cancelled"])
def test_native_subagent_artifacts_reach_existing_parent_artifact_pipeline(status):
    artifact = {"artifact_id": "child-file", "type": "file", "metadata": {
        "url": "https://bucket.example/result.pptx", "file_name": "result.pptx", "preview_status": "unavailable",
    }}
    message = {"role": "tool_callback", "content": [{
        "tool_name": "task", "status": "success", "result": {"type": "json", "content": {
            "task_id": "sub_task", "status": status, "artifacts": [artifact],
        }},
    }]}
    assert artifacts_from_tool_trace(message) == [artifact]
    artifact["metadata"]["url"] = "javascript:alert(1)"
    assert artifacts_from_tool_trace(message) == []
