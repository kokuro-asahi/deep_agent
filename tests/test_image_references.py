from io import BytesIO
from types import SimpleNamespace

from PIL import Image
import pytest

from app import image_references
from app.image_generation import ImageGenerationError
from sandbox_helpers import sandbox


def image_bytes():
    output = BytesIO()
    Image.new("RGB", (128, 128), "red").save(output, "PNG")
    return output.getvalue()


def settings():
    return SimpleNamespace(image_upload_prefix="generated", cos_bucket="images-123", cos_region="ap-shanghai")


@pytest.mark.parametrize("value", ["/etc/passwd", "/workspace/../other/image.png", "/workspace/a\\b.png",
    "https://127.0.0.1/secret.png", "https://images-123.cos.ap-shanghai.myqcloud.com/private/photo.png",
    "https://images-123.cos.ap-shanghai.myqcloud.com/generated/img_" + "a" * 32 + "/generated-1.png?token=secret"])
def test_reference_sources_cannot_read_server_files_or_arbitrary_urls(value):
    with pytest.raises(ImageGenerationError):
        image_references.load_reference_images(settings(), [value])


def test_workspace_reference_reads_only_the_authenticated_session(sandbox, monkeypatch):
    import langgraph.config
    from app.runtime import runtime
    from app.sandbox import backend
    scope = dict(user_id="alice", thread_id="chat", run_id="run1")
    data = image_bytes()
    with sandbox.manager.operation(scope) as handle:
        handle.files.write("/workspace/reference.png", data)
    monkeypatch.setattr(backend, "execution_scope", lambda: scope)
    monkeypatch.setattr(backend, "selected_skills_backend", lambda *args: (None, ()))
    monkeypatch.setattr(langgraph.config, "get_config", lambda: {"configurable": {}})
    monkeypatch.setattr(runtime, "get_sandbox_manager", lambda: sandbox.manager)
    result = image_references.load_reference_images(sandbox.config, ["/workspace/reference.png"])
    assert result[0].content == data
    assert result[0].mime_type == "image/png"
    scope.update(user_id="bob", thread_id="bob_chat", run_id="run2")
    with pytest.raises(ImageGenerationError, match="不存在"):
        image_references.load_reference_images(sandbox.config, ["/workspace/reference.png"])


def test_reference_requires_main_agent_context_and_rejects_symlinks(sandbox, monkeypatch):
    import langgraph.config
    from app.runtime import runtime
    from app.sandbox import backend
    with pytest.raises(ImageGenerationError, match="主 Agent"):
        image_references.load_reference_images(sandbox.config, ["/workspace/reference.png"])
    scope = dict(user_id="alice", thread_id="chat", run_id="run1")
    with sandbox.manager.operation(scope) as handle:
        handle.files.write("/workspace/reference.png", image_bytes())
        (handle.directory / "alias.png").symlink_to(handle.directory / "reference.png")
    monkeypatch.setattr(backend, "execution_scope", lambda: scope)
    monkeypatch.setattr(backend, "selected_skills_backend", lambda *args: (None, ()))
    monkeypatch.setattr(langgraph.config, "get_config", lambda: {"configurable": {}})
    monkeypatch.setattr(runtime, "get_sandbox_manager", lambda: sandbox.manager)
    with pytest.raises(ImageGenerationError, match="符号链接"):
        image_references.load_reference_images(sandbox.config, ["/workspace/alias.png"])


def test_invalid_reference_data_and_empty_lists_are_not_sent_to_model():
    with pytest.raises(ImageGenerationError, match="内容无效"):
        image_references._checked_image("fake.png", b"not an image")
    with pytest.raises(ImageGenerationError, match="至少需要"):
        image_references.load_reference_images(settings(), [])


def test_reference_count_limit_can_be_disabled_without_changing_the_default(monkeypatch):
    paths = [f'/workspace/image-{i}.png' for i in range(9)]
    data = image_bytes()
    monkeypatch.setattr(image_references, '_read_workspace', lambda settings, path: data)
    with pytest.raises(ImageGenerationError, match="数量"):
        image_references.load_reference_images(settings(), paths)
    result = image_references.load_reference_images(settings(), paths, max_references=None)
    assert len(result) == 9
    assert all(image.content == data for image in result)
    with pytest.raises(ImageGenerationError, match="至少需要"):
        image_references.load_reference_images(settings(), [], max_references=None)


def test_previous_generated_cos_image_can_be_reused(monkeypatch):
    url = "https://images-123.cos.ap-shanghai.myqcloud.com/generated/img_" + "a" * 32 + "/generated-1.png"
    monkeypatch.setattr(image_references, "_read_generated", lambda source: image_bytes() if source == url else pytest.fail())
    assert image_references.load_reference_images(settings(), [url])[0].mime_type == "image/png"
