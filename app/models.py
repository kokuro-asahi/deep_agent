"""Model aliases and their server-side connections. Public catalogs contain labels only."""

from os import getenv
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from fastapi import HTTPException
from pydantic import SecretStr

from app.config import get_settings


@dataclass(frozen=True)
class ModelConnectionSpec:
    model: str
    base_url: str
    api_key: SecretStr = field(repr=False)

    def __post_init__(self):
        if isinstance(self.api_key, str):
            object.__setattr__(self, "api_key", SecretStr(self.api_key))


@dataclass(frozen=True)
class ThinkingOptions:
    enable_thinking: bool | None = None
    thinking_parameter: str = "enable_thinking"

    def model_kwargs(self) -> dict:
        if self.enable_thinking is None:
            return {}
        body = {"enable_thinking": self.enable_thinking}
        if self.thinking_parameter == "chat_template_kwargs":
            body = {"chat_template_kwargs": body}
        return {"extra_body": body}


def request_thinking_options(request) -> ThinkingOptions | None:
    if request.enable_thinking is None:
        return None
    return ThinkingOptions(request.enable_thinking, request.thinking_parameter)


def validate_base_url(value: str) -> str:
    try:
        url = urlsplit(value)
        valid = (url.scheme in {"http", "https"} and url.hostname and url.port != 0
                 and url.username is None and url.password is None and not url.query and not url.fragment)
    except ValueError:
        valid = False
    if not valid:
        raise ValueError("base_url 必须是不含凭证、查询参数的 HTTP(S) 基础地址")
    return value.rstrip("/")


def request_model_spec(request, settings=None) -> ModelConnectionSpec | None:
    if request.base_url is None and request.api_key is None:
        resolve_model(request.model, settings)
        return None
    spec = ModelConnectionSpec(request.model, request.base_url, request.api_key)
    spec_connection(spec, settings)
    return spec


def spec_connection(spec: ModelConnectionSpec, settings=None) -> dict[str, str]:
    """Use only the caller's credential for this request's endpoint."""
    return {"model": spec.model, "base_url": validate_base_url(spec.base_url),
            "api_key": spec.api_key.get_secret_value()}


def available_models(settings=None) -> list[str]:
    settings = settings or get_settings()
    return list(dict.fromkeys([settings.agent_model, *getattr(settings, "agent_models", ()),
                              *[profile.id for profile in getattr(settings, "agent_model_configs", ())]]))


def model_catalog() -> dict:
    settings = get_settings()
    profiles = {profile.id: profile for profile in getattr(settings, "agent_model_configs", ())}
    return {"default_model": settings.agent_model,
            "models": [{"id": model, "name": profiles[model].name if model in profiles else model}
                       for model in available_models(settings)]}


def resolve_model(model: str | None, settings=None) -> str:
    settings = settings or get_settings()
    selected = model if model is not None else settings.agent_model
    if selected not in available_models(settings):
        raise HTTPException(422, detail="所选模型不可用，请刷新模型列表后重试")
    return selected


def model_connection(model: str | None, settings=None) -> dict[str, str]:
    settings = settings or get_settings()
    selected = resolve_model(model, settings)
    profile = next((profile for profile in getattr(settings, "agent_model_configs", ())
                    if profile.id == selected), None)
    if profile is not None:
        key = getenv(profile.api_key_env)
        if not key or not key.strip():
            raise RuntimeError(f"模型 {selected} 缺少 API Key，请设置 {profile.api_key_env}")
        return {"model": profile.model, "base_url": profile.base_url, "api_key": key.strip()}
    if not settings.openai_api_key:
        raise RuntimeError("缺少 DASHSCOPE_API_KEY 或 OPENAI_API_KEY")
    if not settings.openai_base_url:
        raise RuntimeError("缺少 BASE_URL 或 OPENAI_BASE_URL")
    return {"model": selected, "base_url": settings.openai_base_url, "api_key": settings.openai_api_key}
