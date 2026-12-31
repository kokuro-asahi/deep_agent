import json
from dataclasses import dataclass
from importlib import import_module
from collections.abc import Callable
from datetime import datetime
from http.client import HTTPResponse
from time import perf_counter
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.config import get_settings
from app.image_generation import ImageGenerationService
from app.observability import duration_ms, log_agent_event
from app.retry import retry_sync
from app.skill_tools import skill_tool_registry


def get_current_time(timezone_name: str = "Asia/Shanghai") -> str:
    """Get the current time for an IANA timezone, such as Asia/Shanghai or UTC."""
    try:
        timezone = ZoneInfo(timezone_name)
    except ZoneInfoNotFoundError:
        return f"Unknown timezone: {timezone_name}"
    return datetime.now(timezone).isoformat(timespec="seconds")


def generate_image(
    prompt: str,
    n: int = 1,
    reference_images: list[str] | None = None,
) -> dict[str, Any]:
    """根据提示词生成图片，或使用参考图编辑、垫图生图，并上传至 COS。

    用户要求参考上传图片、修改图片、换背景、保持人物或构图时，必须传入 reference_images，不能只用文字复述图片。
    reference_images 按顺序提供 1–8 张图：用户上传图片用消息中的 /workspace 完整路径，
    本工具之前生成的图片优先使用返回的 path；也支持返回的登录下载链接及历史 COS URL。
    不要使用服务器本机路径。
    prompt 明确每张图的用途以及需要保留、修改的内容。有参考图时由主 Agent 调用编辑接口。
    n 为生成数量，默认 1；仅在用户明确需要多个方案时增大该值。
    模型、输出格式及水印使用当前配置；参考图编辑的目标尺寸使用 IMAGE_DEFAULT_SIZE。
    成功后图片会由前端自动展示。单独生图时简短确认，勿重复输出图片链接或交付报告。
    图片保存到当前会话沙箱 COS；后续视频、剪辑或 PPT 任务使用返回的 path 直接读取，继续交付最终文件。
    """
    settings = get_settings()
    options = {}
    if reference_images is not None:
        from app.image_references import load_reference_images
        options["reference_images"] = load_reference_images(settings, reference_images)
    return ImageGenerationService(settings).generate_and_upload(prompt, n=n, **options)


def make_workspace_generate_image(settings, workspace):
    def generate_image(prompt: str, n: int = 1, reference_images: list[str] | None = None) -> dict[str, Any]:
        """生成图片并保存到本子任务的沙箱成果目录，返回 path 和登录后可访问的预览链接。

        后续制作使用返回的 path。参考图编辑需由主 Agent 调用，请将具体需求和材料路径交给主 Agent。
        """
        if reference_images is not None:
            raise ValueError("参考图编辑需要由主 Agent 调用")
        from app.sandbox.generated import GeneratedMediaStore
        storage = GeneratedMediaStore(settings, workspace=workspace)
        return ImageGenerationService(settings, media_store=storage).generate_and_upload(prompt, n=n)

    return generate_image


class BochaUnavailableError(RuntimeError):
    """A temporary Bocha failure that persisted through retries."""


def bocha_search(query: str, count: int = 5, freshness: str = "noLimit") -> dict[str, Any]:
    """Search the web with Bocha AI Search and return concise web results for current facts."""
    query = query.strip()
    if not query:
        raise ValueError("搜索内容不能为空")

    count = max(1, min(count, 10))
    settings = get_settings()
    if not settings.bocha_api_key:
        raise RuntimeError("缺少 BOCHA_API_KEY，无法调用博查搜索")

    payload = {
        "query": query,
        "freshness": freshness,
        "summary": True,
        "count": count,
    }
    request = Request(
        settings.bocha_api_url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {settings.bocha_api_key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )

    start_time = perf_counter()
    input_summary = {"query": query, "count": count, "freshness": freshness}
    try:
        result = retry_sync(
            lambda: _send_bocha_request(request),
            attempts=3,
            initial_delay=0.5,
            retry_exceptions=(_RetryableBochaError,),
            on_retry=lambda attempt, exc, delay: log_agent_event(
                event_type="retry",
                event_name="bocha_search",
                status="retrying",
                attempt=attempt,
                input_summary={**input_summary, "next_delay_seconds": delay},
                error=exc,
            ),
        )
    except _RetryableBochaError as exc:
        log_agent_event(
            event_type="tool",
            event_name="bocha_search",
            status="failed",
            duration_ms=duration_ms(start_time),
            input_summary=input_summary,
            error=exc,
        )
        raise BochaUnavailableError(
            "博查搜索在重试后仍不可用，本次查询未取得结果。请使用已取得的资料继续，并说明联网核实的限制。"
        ) from exc
    except Exception as exc:
        log_agent_event(
            event_type="tool",
            event_name="bocha_search",
            status="failed",
            duration_ms=duration_ms(start_time),
            input_summary=input_summary,
            error=exc,
        )
        raise

    normalized = _normalize_bocha_result(query, result)
    log_agent_event(
        event_type="tool",
        event_name="bocha_search",
        status="completed",
        duration_ms=duration_ms(start_time),
        input_summary=input_summary,
        output_summary={
            "count": normalized["count"],
            "titles": [item.get("title", "") for item in normalized["results"][:3]],
        },
    )
    return normalized


class _RetryableBochaError(RuntimeError):
    pass


def _send_bocha_request(request: Request) -> dict[str, Any]:
    try:
        with urlopen(request, timeout=30) as response:
            return _read_json_response(response)
    except HTTPError as exc:
        error_body = exc.read().decode("utf-8", errors="replace")
        if exc.code >= 500:
            raise _RetryableBochaError(f"博查 API 请求失败：HTTP {exc.code}，{error_body}") from exc
        raise RuntimeError(f"博查 API 请求失败：HTTP {exc.code}，{error_body}") from exc
    except URLError as exc:
        raise _RetryableBochaError(f"博查 API 网络请求失败：{exc.reason}") from exc
    except TimeoutError as exc:
        raise _RetryableBochaError("博查 API 请求超时") from exc


def _read_json_response(response: HTTPResponse) -> dict[str, Any]:
    body = response.read().decode("utf-8")
    parsed = json.loads(body)
    if not isinstance(parsed, dict):
        raise ValueError("博查 API 响应不是 JSON 对象")
    return parsed


def _normalize_bocha_result(query: str, result: dict[str, Any]) -> dict[str, Any]:
    items: list[dict[str, Any]] = []
    for item in _extract_bocha_web_pages(result):
        if not isinstance(item, dict):
            continue
        items.append(
            {
                "title": item.get("name", ""),
                "url": item.get("url", ""),
                "site_name": item.get("siteName", ""),
                "date_published": item.get("datePublished", ""),
                "snippet": (item.get("summary") or item.get("snippet") or "")[:800],
            }
        )

    return {
        "query": query,
        "count": len(items),
        "results": items,
    }


def _extract_bocha_web_pages(result: dict[str, Any]) -> list[Any]:
    legacy_web_pages = result.get("data", {}).get("webPages", {}).get("value", [])
    if isinstance(legacy_web_pages, list) and legacy_web_pages:
        return legacy_web_pages

    pages: list[Any] = []
    messages = result.get("messages", [])
    if not isinstance(messages, list):
        return pages

    for message in messages:
        if not isinstance(message, dict) or message.get("content_type") != "webpage":
            continue
        content = _parse_bocha_content(message.get("content"))
        value = content.get("value") if isinstance(content, dict) else None
        if isinstance(value, list):
            pages.extend(value)
    return pages


def _parse_bocha_content(content: Any) -> Any:
    if isinstance(content, str):
        try:
            return json.loads(content)
        except json.JSONDecodeError:
            return {}
    return content


@dataclass(frozen=True)
class ToolGroup:
    flag: str
    module: str
    names: tuple[str, ...]
    main_only: bool = False


OPTIONAL_TOOL_GROUPS = (
    ToolGroup("image_generation_enabled", __name__, ("generate_image",)),
    ToolGroup("video_generation_enabled", "app.video_generation", (
        "submit_image_video", "submit_audio_video", "get_video_status", "download_video",
    ), main_only=True),
)
OPTIONAL_TOOL_NAMES = frozenset(name for group in OPTIONAL_TOOL_GROUPS for name in group.names)


def enabled_tool_groups() -> tuple[ToolGroup, ...]:
    settings = get_settings()
    return tuple(group for group in OPTIONAL_TOOL_GROUPS if getattr(settings, group.flag, False))


def get_agent_tools(active_skill_ids: tuple[str, ...] = ()) -> list[Callable[..., Any]]:
    built_in_tools = [get_current_time, bocha_search]
    for group in enabled_tool_groups():
        module = import_module(group.module)
        built_in_tools.extend(getattr(module, name) for name in group.names)
    skill_tools = skill_tool_registry.tools_for(active_skill_ids)
    # Disabled built-ins must not reappear through a skill with the same name.
    built_in_names = OPTIONAL_TOOL_NAMES.union(tool.__name__ for tool in built_in_tools)
    duplicate_names = built_in_names.intersection(tool.__name__ for tool in skill_tools)
    if duplicate_names:
        raise RuntimeError(f"Skill tool conflicts with built-in tool: {', '.join(sorted(duplicate_names))}")
    return [*built_in_tools, *skill_tools]
