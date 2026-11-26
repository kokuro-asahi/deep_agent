from contextlib import contextmanager
from io import BytesIO
import json
import os
from pathlib import Path
import subprocess
import sys

import httpx
from PIL import Image
from pptx import Presentation
import pytest
from pydantic import ValidationError

from app.skill_tools import _load_module


SCRIPT = Path(__file__).resolve().parents[1] / "skills/ppt-generation/scripts/render.py"
renderer = _load_module(SCRIPT)
PresentationRenderer = renderer.PresentationRenderer


def settings(**overrides):
    return renderer.RenderSettings(**{"ppt_preview_enabled": False,
        "image_host": "test-123.cos.ap-guangzhou.myqcloud.com", **overrides})


def test_editable_deck_and_manifest_work_without_server_app(tmp_path):
    result = PresentationRenderer(settings()).generate("季度汇报 / 草案", [
        {"layout": "cover", "title": "季度汇报", "subtitle": "产品与研发"},
        {"title": "工作成果", "bullets": ["完成沙箱迁移"], "notes": "补充演讲内容"},
        {"layout": "closing", "title": "谢谢"},
    ], tmp_path)
    deck = Presentation(result["files"][0]["path"])
    assert len(deck.slides) == 3 and round(deck.slide_width / deck.slide_height, 3) == 1.778
    text = "\n".join(shape.text for slide in deck.slides for shape in slide.shapes if shape.has_text_frame)
    assert "完成沙箱迁移" in text and "补充演讲内容" not in text
    assert "补充演讲内容" in deck.slides[1].notes_slide.notes_text_frame.text
    assert deck.core_properties.title == "季度汇报 / 草案"
    assert json.loads(Path(result["manifest_path"]).read_text())["files"][0]["slide_count"] == 3
    command = subprocess.run([sys.executable, str(SCRIPT), "--help"], cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": ""}, capture_output=True, text=True, timeout=15)
    assert command.returncode == 0, command.stderr
    assert "--input" in command.stdout and "from app" not in SCRIPT.read_text()


@pytest.mark.parametrize("theme", ["business", "forest", "sunset", "ink"])
def test_themes_preserve_content_and_backgrounds(tmp_path, theme):
    result = PresentationRenderer(settings()).generate("主题测试", [
        {"title": "封面", "layout": "cover"}, {"title": "正文", "bullets": ["核心内容保留"]},
    ], tmp_path, theme)
    deck = Presentation(result["files"][0]["path"])
    assert str(deck.slides[0].background.fill.fore_color.rgb) == renderer.THEMES[theme]["hero"]
    assert str(deck.slides[1].background.fill.fore_color.rgb) == renderer.THEMES[theme]["background"]
    assert any("核心内容保留" in shape.text for shape in deck.slides[1].shapes if shape.has_text_frame)


@pytest.mark.parametrize("slides", [[], [{"title": " "}], [{"title": "a", "layout": "invalid"}],
    [{"title": "a", "layout": "image"}], [{"title": "a", "bullets": ["a"] * 7}],
    [{"title": "a\x00"}], [{"title": "a", "image_url": "https://example.com/a.png"}], [{"title": "a"}] * 51])
def test_invalid_content_is_rejected(tmp_path, slides):
    with pytest.raises(ValidationError):
        PresentationRenderer(settings()).generate("标题", slides, tmp_path)
    assert not list(tmp_path.iterdir())


def test_dense_slides_and_disabled_feature_fail_explicitly(tmp_path):
    with pytest.raises(renderer.PresentationError, match="拆分"):
        PresentationRenderer(settings()).generate("标题", [
            {"layout": "cover", "title": "标题", "bullets": ["长" * 160] * 6}], tmp_path)
    with pytest.raises(renderer.PresentationError, match="未启用"):
        PresentationRenderer(settings(ppt_generation_enabled=False)).generate("标题", [{"title": "正文"}], tmp_path)


@pytest.mark.parametrize("fails", [False, True])
def test_pdf_preview_and_fallback_preserve_ppt(monkeypatch, tmp_path, fails):
    def convert(self, source):
        if fails:
            raise FileNotFoundError("private renderer details")
        preview = source.with_suffix(".pdf")
        preview.write_bytes(b"%PDF-1.7 test")
        return preview

    monkeypatch.setattr(PresentationRenderer, "convert_to_pdf", convert)
    result = PresentationRenderer(settings(ppt_preview_enabled=True)).generate("预览", [{"title": "正文"}], tmp_path)
    file = result["files"][0]
    assert Path(file["path"]).is_file()
    assert file["preview_status"] == ("unavailable" if fails else "ready")
    assert "private renderer details" not in json.dumps(result)


def test_converter_uses_isolated_profile_and_validates_pdf(monkeypatch, tmp_path):
    source = tmp_path / "slides.pptx"
    source.write_bytes(b"pptx")
    calls = []

    def convert(command, **kwargs):
        calls.append((command, kwargs))
        (tmp_path / "preview" / "slides.pdf").write_bytes(b"%PDF-1.7 test")

    monkeypatch.setattr(renderer.subprocess, "run", convert)
    assert PresentationRenderer(settings()).convert_to_pdf(source).read_bytes().startswith(b"%PDF-")
    assert any("UserInstallation=file:" in value for value in calls[0][0])
    assert calls[0][1]["timeout"] > 0 and not calls[0][1].get("shell", False)


@pytest.mark.parametrize("url", ["file:///etc/passwd", "http://127.0.0.1/a.png", "https://example.com/a.png",
    "https://test-123.cos.ap-guangzhou.myqcloud.com.evil.com/a.png",
    "https://user@test-123.cos.ap-guangzhou.myqcloud.com/a.png"])
def test_image_sources_remain_restricted_to_configured_cos(url, tmp_path):
    with pytest.raises(renderer.PresentationError, match="当前 COS"):
        PresentationRenderer(settings())._download_image(url, tmp_path / "image.png")


@pytest.mark.parametrize("invalid", [False, True])
def test_download_and_embed_images(monkeypatch, tmp_path, invalid):
    data = BytesIO()
    Image.new("RGB", (160, 90), "blue").save(data, format="WEBP")
    url = "https://test-123.cos.ap-guangzhou.myqcloud.com/image.webp"

    @contextmanager
    def stream(method, requested_url, **kwargs):
        assert requested_url == url and kwargs["follow_redirects"] is False
        yield httpx.Response(200, content=b"invalid" if invalid else data.getvalue(), request=httpx.Request(method, url))

    monkeypatch.setattr(httpx, "stream", stream)
    service = PresentationRenderer(settings())
    if invalid:
        with pytest.raises(renderer.PresentationError, match="下载或解码失败"):
            service.generate("图文", [{"title": "配图", "layout": "image", "image_url": url}], tmp_path)
    else:
        result = service.generate("图文", [{"title": "配图", "layout": "image", "image_url": url}], tmp_path)
        pictures = [shape for shape in Presentation(result["files"][0]["path"]).slides[0].shapes if shape.shape_type == 13]
        assert len(pictures) == 1 and pictures[0].image.ext == "png"
        assert abs(pictures[0].width / pictures[0].height - 160 / 90) < .01


def test_private_workspace_image_can_be_embedded_without_http(monkeypatch, tmp_path):
    monkeypatch.setattr(renderer, 'WORKSPACE_ROOT', tmp_path)
    image = tmp_path / 'generated.png'
    Image.new('RGB', (160, 90), 'blue').save(image)
    monkeypatch.setattr(httpx, 'stream', lambda *args, **kwargs: pytest.fail('Unexpected image download'))
    result = PresentationRenderer(settings()).generate('配图', [
        {'title': '图片', 'layout': 'image', 'image_url': str(image)}], tmp_path / 'output')
    pictures = [shape for shape in Presentation(result['files'][0]['path']).slides[0].shapes if shape.shape_type == 13]
    assert len(pictures) == 1
    alias = tmp_path / 'alias.png'
    alias.symlink_to(image)
    with pytest.raises(renderer.PresentationError):
        PresentationRenderer(settings())._download_image(str(alias), tmp_path / 'normalized.png')
    with pytest.raises(renderer.PresentationError):
        PresentationRenderer(settings())._download_image('/etc/passwd', tmp_path / 'normalized.png')
