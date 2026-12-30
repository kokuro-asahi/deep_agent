from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, StrictBool, field_validator, model_validator

from app.role_prompts import SUPPORTED_AGENT_ROLES, is_supported_agent_role
from app.models import validate_base_url


class TextContent(BaseModel):
    type: Literal["text"]
    text: str = Field(min_length=1)


class ImageContent(BaseModel):
    type: Literal["image"]
    url: str = Field(min_length=1)
    object_key: str | None = None
    mime_type: str | None = None
    file_name: str | None = None
    source_file_id: str | None = Field(default=None, max_length=256)
    size_bytes: int | None = Field(default=None, ge=0)


class FileContent(BaseModel):
    type: Literal["file"]
    url: str = Field(min_length=1, max_length=16384)
    file_name: str = Field(min_length=1, max_length=200)
    mime_type: str | None = None
    size_bytes: int | None = Field(default=None, ge=0)
    source_file_id: str | None = Field(default=None, max_length=256)


ContentBlock = TextContent | ImageContent | FileContent


class RunRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    user_id: str = Field(min_length=1)
    thread_id: str | None = None
    stream: bool = True
    model: str | None = Field(default=None, min_length=1, max_length=256)
    base_url: str | None = Field(default=None, min_length=1, max_length=2048)
    api_key: SecretStr | None = Field(default=None, min_length=1, max_length=16384,
                                    description="本轮模型服务的真实 API Key")
    enable_thinking: StrictBool | None = None
    thinking_parameter: Literal["enable_thinking", "chat_template_kwargs"] = "enable_thinking"
    content: list[ContentBlock] = Field(min_length=1)
    agent_role: str | None = None
    agent_prompt: str | None = None
    active_skill_ids: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("model", "base_url", "api_key", mode="before")
    @classmethod
    def trim_model_parameters(cls, value):
        return value.strip() if isinstance(value, str) else value

    @field_validator("base_url")
    @classmethod
    def validate_model_base_url(cls, value):
        return validate_base_url(value) if value is not None else None

    @model_validator(mode="after")
    def require_model_connection_parameters(self):
        if self.base_url is not None or self.api_key is not None:
            if not self.model or not self.base_url or self.api_key is None:
                raise ValueError("自定义模型需要同时提供 model、base_url 和 api_key（真实 Key）")
        return self

    @model_validator(mode="before")
    @classmethod
    def reject_request_key_environment(cls, value):
        if isinstance(value, dict) and "api_key_env" in value:
            raise ValueError("请使用 api_key 传入真实 API Key，不再接受 api_key_env")
        return value

    @model_validator(mode="after")
    def validate_thinking_parameters(self):
        if self.thinking_parameter != "enable_thinking" and self.enable_thinking is None:
            raise ValueError("chat_template_kwargs 格式需要同时提供 enable_thinking")
        return self

    @field_validator("agent_role")
    @classmethod
    def validate_agent_role(cls, value: str | None) -> str | None:
        if value is None:
            return None
        role = value.strip()
        if not role:
            return None
        if not is_supported_agent_role(role):
            allowed = "、".join(SUPPORTED_AGENT_ROLES)
            raise ValueError(f"agent_role must be one of: {allowed}")
        return role

    @field_validator("agent_prompt")
    @classmethod
    def validate_agent_prompt(cls, value: str | None) -> str | None:
        if value is None:
            return None
        prompt = value.strip()
        return prompt or None

    @field_validator("active_skill_ids")
    @classmethod
    def validate_active_skill_ids(cls, value: list[str]) -> list[str]:
        normalized = [skill_id.strip() for skill_id in value if skill_id.strip()]
        if len(normalized) != len(set(normalized)):
            raise ValueError("active_skill_ids must not contain duplicates")
        return normalized

    @model_validator(mode="after")
    def require_role_for_new_thread(self) -> "RunRequest":
        if not self.thread_id and not self.agent_role and not self.agent_prompt:
            raise ValueError("agent_role or agent_prompt is required when thread_id is empty")
        return self


class Usage(BaseModel):
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    cached_input_tokens: int | None = Field(
        default=None, ge=0, description="Cached input tokens reported by the model provider, or null when unavailable."
    )


class RunCreateRequest(RunRequest):
    # Bundled workspace only; the public API uses RunRequest with a required user_id.
    user_id: str | None = Field(default=None, min_length=1)


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=100)
    password: SecretStr = Field(min_length=1, max_length=1024)


class CurrentUser(BaseModel):
    user_id: str
    username: str
    access_level: int = Field(ge=1, le=3)
    is_admin: bool


class LoginResponse(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_at: datetime
    user: CurrentUser


class ManagedUser(CurrentUser):
    is_active: bool
    created_at: datetime
    updated_at: datetime
    last_login_at: datetime | None = None


class ManagedUserList(BaseModel):
    users: list[ManagedUser]
    total: int


class AccountCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: str = Field(min_length=1, max_length=100)
    password: SecretStr = Field(min_length=1, max_length=1024)
    access_level: int = Field(default=1, ge=1, le=3, strict=True)
    is_admin: bool = False
    is_active: bool = True

    @field_validator("username")
    @classmethod
    def normalize_username(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("账号不能为空")
        return value


class AccountUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: str | None = Field(default=None, min_length=1, max_length=100)
    password: SecretStr | None = Field(default=None, min_length=1, max_length=1024)
    access_level: int | None = Field(default=None, ge=1, le=3, strict=True)
    is_admin: bool | None = None
    is_active: bool | None = None

    @field_validator("username")
    @classmethod
    def normalize_username(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return AccountCreate.normalize_username(value)

    @model_validator(mode="after")
    def require_changes(self) -> "AccountUpdate":
        if not self.model_fields_set or any(getattr(self, field) is None for field in self.model_fields_set):
            raise ValueError("请提供需要修改的字段，字段值不能为 null")
        return self


class ErrorInfo(BaseModel):
    code: str
    message: str
    retryable: bool = False


class TodoItem(BaseModel):
    content: str
    status: Literal["pending", "in_progress", "completed"]


class RunResponse(BaseModel):
    run_id: str
    user_id: str
    thread_id: str
    status: Literal["pending", "running", "cancelling", "cancelled", "completed", "failed"]
    message: str = ""
    usage: Usage = Field(default_factory=Usage)
    error: ErrorInfo | None = None
    todos: list[TodoItem] = Field(default_factory=list)
    artifacts: list[dict[str, Any]] = Field(default_factory=list)


class RunAccepted(BaseModel):
    run_id: str
    user_id: str
    thread_id: str
    status: Literal["running"] = "running"


class MessageSide(BaseModel):
    content: list[dict[str, Any]]
    created_at: datetime | None = None


class ToolMessageRecord(MessageSide):
    role: Literal["tool_call", "tool_callback"]


class ConversationEvent(BaseModel):
    event: Literal["message.delta", "tool.call.started", "tool.call.completed", "tool.call.failed",
                   "artifact.created", "run.failed"]
    data: dict[str, Any]


class ConversationMessage(BaseModel):
    message_id: str
    run_id: str
    sequence: int
    user: MessageSide | None = None
    assistant: MessageSide | None = None
    tool_messages: list[ToolMessageRecord] = Field(default_factory=list)
    events: list[ConversationEvent] = Field(default_factory=list)


class ThreadMessagesResponse(BaseModel):
    user_id: str
    thread_id: str
    page: int
    page_size: int
    total_pages: int
    total_messages: int
    has_more: bool
    messages: list[ConversationMessage]
    todos: list[TodoItem] = Field(default_factory=list)
    run_status: Literal["pending", "running", "cancelling", "cancelled", "completed", "failed"] | None = None
    active_run_id: str | None = None
    active_run_events: list[dict[str, Any]] = Field(default_factory=list)


class UserListResponse(BaseModel):
    users: list[str]


class ThreadSummary(BaseModel):
    thread_id: str
    title: str
    agent_role: str | None = None
    active_skill_ids: list[str] = Field(default_factory=list)
    updated_at: datetime


class UserThreadsResponse(BaseModel):
    user_id: str
    threads: list[ThreadSummary]
