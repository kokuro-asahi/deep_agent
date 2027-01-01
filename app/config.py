import json
import re
from dataclasses import dataclass
from functools import lru_cache
from os import getenv
from pathlib import Path
from urllib.parse import quote_plus, urlsplit

try:
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover - dependency is optional at import time
    load_dotenv = None


if load_dotenv:
    load_dotenv()


PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _csv_env(value: str | None, default: str = "") -> list[str]:
    source = default if value is None else value
    return [item.strip() for item in source.split(",") if item.strip()]


def _mapping_env(value: str | None, default: str) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for pair in _csv_env(value, default):
        ratio, separator, size = pair.partition("=")
        if not separator or not ratio.strip() or not size.strip():
            raise ValueError("IMAGE_ASPECT_RATIO_SIZES 必须使用 画幅=尺寸 格式")
        mapping[ratio.strip()] = size.strip()
    return mapping


def _int_env(name: str, default: int) -> int:
    value = getenv(name)
    if value is None:
        return default
    try:
        return int(value)
    except ValueError:
        return default


def _model_temperature() -> float:
    try:
        value = float(getenv("MODEL_TEMPERATURE", "0.2"))
    except ValueError:
        return 0.2
    return value if 0 <= value <= 2 else 0.2


def _ratio_env(name: str, default: float) -> float:
    try:
        value = float(getenv(name, ""))
    except ValueError:
        return default
    return value if 0 <= value < 1 else default


def _bool_env(name: str, default: bool) -> bool:
    value = getenv(name)
    if value is None:
        return default
    return value.strip().lower() not in {"0", "false", "no", "off"}


@dataclass(frozen=True)
class ModelProfile:
    id: str
    name: str
    model: str
    base_url: str
    api_key_env: str


def _model_profiles_env(value: str | None) -> tuple[ModelProfile, ...]:
    if value is None or not value.strip():
        return ()
    try:
        entries = json.loads(value)
    except (ValueError, TypeError):
        raise ValueError("AGENT_MODEL_CONFIGS 必须是有效的 JSON 数组") from None
    if not isinstance(entries, list):
        raise ValueError("AGENT_MODEL_CONFIGS 必须是 JSON 数组")
    profiles = []
    seen = set()
    for index, entry in enumerate(entries, 1):
        prefix = f"AGENT_MODEL_CONFIGS 第 {index} 项"
        allowed = {"id", "name", "model", "base_url", "api_key_env"}
        if not isinstance(entry, dict) or set(entry) - allowed:
            raise ValueError(f"{prefix}仅支持 id、name、model、base_url、api_key_env 字段")
        if any(not isinstance(item, str) or not item.strip() for item in entry.values()):
            raise ValueError(f"{prefix}的字段必须是非空字符串")
        fields = {key: item.strip() for key, item in entry.items()}
        if not {"id", "base_url", "api_key_env"} <= fields.keys():
            raise ValueError(f"{prefix}缺少 id、base_url 或 api_key_env")
        if len(fields["id"]) > 256 or fields["id"] in seen:
            raise ValueError(f"{prefix}的 id 重复或超过 256 个字符")
        try:
            url = urlsplit(fields["base_url"])
            valid_url = (url.scheme in {"http", "https"} and url.hostname and not url.username
                         and not url.password and not url.query and not url.fragment)
        except ValueError:
            valid_url = False
        if not valid_url:
            raise ValueError(f"{prefix}的 base_url 必须为不含凭证的 HTTP(S) 地址")
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", fields["api_key_env"]):
            raise ValueError(f"{prefix}的 api_key_env 必须是环境变量名称")
        profiles.append(ModelProfile(id=fields["id"], name=fields.get("name", fields["id"]),
            model=fields.get("model", fields["id"]), base_url=fields["base_url"],
            api_key_env=fields["api_key_env"]))
        seen.add(fields["id"])
    return tuple(profiles)


class Settings:
    auth_session_ttl_seconds: int = max(60, _int_env("AUTH_SESSION_TTL_SECONDS", 86400))
    auth_cookie_secure: bool = _bool_env("AUTH_COOKIE_SECURE", False)
    cors_allowed_origins: tuple[str, ...] = tuple(_csv_env(getenv("CORS_ALLOWED_ORIGINS")))
    auth_admin_username: str = getenv("AUTH_ADMIN_USERNAME", "admin")
    auth_admin_password: str = getenv("AUTH_ADMIN_PASSWORD", "admin")
    pg_pool_min: int = max(1, _int_env("PG_POOL_MIN", 8))
    pg_pool_max: int = max(1, _int_env("PG_POOL_MAX", 64))
    checkpoint_pool_min: int = max(1, _int_env("CHECKPOINT_POOL_MIN", 4))
    checkpoint_pool_max: int = max(1, _int_env("CHECKPOINT_POOL_MAX", 32))
    checkpoint_savers: int = max(1, _int_env("CHECKPOINT_SAVERS", 16))
    pg_user: str = getenv("PG_USER", "agent")
    pg_password: str = getenv("PG_PASSWORD", "agent")
    pg_database: str = getenv("PG_DATABASE", "agent_backend")
    pg_host: str = getenv("PG_HOST", "127.0.0.1")
    pg_port: str = getenv("PG_PORT", "5432")
    agent_backend: str = getenv("AGENT_BACKEND", "echo")
    policy_mcp_url: str = getenv("POLICY_MCP_URL", "http://10.1.80.12:9020/mcp")
    policy_mcp_token: str | None = getenv("POLICY_MCP_TOKEN")
    policy_mcp_env_file: str = getenv(
        "POLICY_MCP_ENV_FILE", "/opt/Workspace/CRX/enterprice_policy_kb/.env"
    )
    model_temperature: float = _model_temperature()
    agent_model: str = getenv("AGENT_MODEL") or getenv("MODEL", "qwen-plus")
    agent_models: tuple[str, ...] = tuple(_csv_env(getenv("AGENT_MODELS")))
    agent_model_configs: tuple[ModelProfile, ...] = _model_profiles_env(getenv("AGENT_MODEL_CONFIGS"))

    long_document_split_threshold: int = max(1, _int_env("LONG_DOCUMENT_SPLIT_THRESHOLD", 50000))
    long_document_chunk_chars: int = max(1000, _int_env("LONG_DOCUMENT_CHUNK_CHARS", 20000))
    long_document_max_calls: int = max(1, _int_env("LONG_DOCUMENT_MAX_CALLS", 32))
    long_document_summary_chars: int = max(1, _int_env("LONG_DOCUMENT_SUMMARY_CHARS", 3000))
    long_document_extract_chars: int = max(1, _int_env("LONG_DOCUMENT_EXTRACT_CHARS", 12000))
    long_document_merge_chars: int = max(1, _int_env("LONG_DOCUMENT_MERGE_CHARS", 12000))
    long_document_merge_group_size: int = max(2, _int_env("LONG_DOCUMENT_MERGE_GROUP_SIZE", 4))

    document_memory_query_limit: int = max(1, _int_env("DOCUMENT_MEMORY_QUERY_LIMIT", 10))
    document_memory_query_chars: int = max(1, _int_env("DOCUMENT_MEMORY_QUERY_CHARS", 4000))
    document_evidence_chars: int = max(1, _int_env("DOCUMENT_EVIDENCE_CHARS", 3000))
    document_memory_max_jobs: int = max(1, _int_env("DOCUMENT_MEMORY_MAX_JOBS", 8))
    active_context_retain_chars: int = max(0, _int_env("ACTIVE_CONTEXT_RETAIN_CHARS", 40000))

    long_writing_max_target_chars: int = max(100, _int_env("LONG_WRITING_MAX_TARGET_CHARS", 6000))
    long_writing_target_chars: int = min(long_writing_max_target_chars,
                                         max(100, _int_env("LONG_WRITING_TARGET_CHARS", 2000)))
    long_writing_max_sections: int = max(2, _int_env("LONG_WRITING_MAX_SECTIONS", 200))
    long_writing_max_calls: int = max(1, _int_env("LONG_WRITING_MAX_CALLS", 12))
    long_writing_previous_chars: int = max(0, _int_env("LONG_WRITING_PREVIOUS_CHARS", 900))
    long_writing_state_chars: int = max(1, _int_env("LONG_WRITING_STATE_CHARS", 800))
    long_writing_max_retries: int = max(0, _int_env("LONG_WRITING_MAX_RETRIES", 1))

    agent_summary_trigger_tokens: int = max(1, _int_env("AGENT_SUMMARY_TRIGGER_TOKENS", 100000))
    agent_filesystem_root: str = getenv("AGENT_FILESYSTEM_ROOT", str(PROJECT_ROOT))
    agent_skills_paths: tuple[str, ...] = tuple(_csv_env(getenv("AGENT_SKILLS_PATHS"), "skills"))
    sandbox_max_concurrency: int = max(1, min(32, _int_env("SANDBOX_MAX_CONCURRENCY", 8)))
    sandbox_enabled: bool = _bool_env("SANDBOX_ENABLED", False)
    sandbox_template: str = getenv("SANDBOX_TEMPLATE", "")
    sandbox_domain: str = getenv("E2B_DOMAIN", "ap-guangzhou.tencentags.com")
    sandbox_api_key: str | None = getenv("E2B_API_KEY")
    sandbox_cos_mount: str = getenv("SANDBOX_COS_MOUNT", "")
    # COS path pattern; {reuse_key} avoids dotenv interpolation of ${reuse_key}.
    sandbox_cos_path: str = getenv("SANDBOX_COS_PATH", "")
    sandbox_cos_bucket: str = getenv("SANDBOX_COS_BUCKET", "")
    sandbox_cos_region: str = getenv("SANDBOX_COS_REGION", "")
    sandbox_ttl_seconds: int = _int_env("SANDBOX_TTL_SECONDS", 3600)
    sandbox_command_timeout_seconds: int = _int_env("SANDBOX_COMMAND_TIMEOUT_SECONDS", 120)
    sandbox_skills_max_bytes: int = max(1, _int_env("SANDBOX_SKILLS_MAX_BYTES", 64 * 1024 * 1024))
    sandbox_user: str = getenv("SANDBOX_USER", "user")
    sandbox_artifact_prefix: str = getenv("SANDBOX_ARTIFACT_PREFIX", "sandbox-artifacts")
    max_consecutive_format_errors: int = _int_env("MAX_CONSECUTIVE_FORMAT_ERRORS", 3)
    max_total_format_errors: int = _int_env("MAX_TOTAL_FORMAT_ERRORS", 10)
    max_tool_calls: int = _int_env("MAX_TOOL_CALLS", 10)
    model_first_token_timeout_seconds = max(1, _int_env("MODEL_FIRST_TOKEN_TIMEOUT_SECONDS", 500))
    run_max_duration_seconds = _int_env("RUN_MAX_DURATION_SECONDS", 3600)
    task_max_revision_rounds = max(0, _int_env("TASK_MAX_REVISION_ROUNDS", 2))
    progress_thresholds = getenv("PROGRESS_THRESHOLDS", "5,8,12,20")
    tool_repeat_warning_threshold = max(1, _int_env("TOOL_REPEAT_WARNING_THRESHOLD", 3))
    tool_repeat_block_threshold = max(1, _int_env("TOOL_REPEAT_BLOCK_THRESHOLD", 5))
    tool_repeat_diagnostics = _bool_env("TOOL_REPEAT_DIAGNOSTICS", True)
    run_finalize_reserve_ratio = _ratio_env("RUN_FINALIZE_RESERVE_RATIO", 0.15)
    subagent_max_tool_calls: int | None = (
        _int_env("SUBAGENT_MAX_TOOL_CALLS", max_tool_calls) if getenv("SUBAGENT_MAX_TOOL_CALLS") else None
    )
    subagents_enabled: bool = _bool_env("SUBAGENTS_ENABLED", True)
    subagent_concurrency: int = max(1, _int_env("SUBAGENT_CONCURRENCY", 4))
    subagent_timeout_seconds: int = max(10, _int_env("SUBAGENT_TIMEOUT_SECONDS", 600))
    openai_api_key: str | None = getenv("OPENAI_API_KEY") or getenv("DASHSCOPE_API_KEY")
    dashscope_direct: bool = _bool_env("DASHSCOPE_DIRECT", False)
    openai_base_url: str | None = getenv("OPENAI_BASE_URL") or getenv("BASE_URL")
    public_base_url: str = getenv("PUBLIC_BASE_URL", "http://127.0.0.1:8000")
    bocha_api_key: str | None = getenv("BOCHA_API_KEY")
    bocha_api_url: str = getenv("BOCHA_API_URL", "https://api.bocha.cn/v1/ai-search")
    model_guard_enabled: bool = getenv("MODEL_GUARD_ENABLED", "true").lower() not in {"0", "false", "no"}
    model_guard_response: str | None = getenv("MODEL_GUARD_RESPONSE")

    cos_secret_id: str | None = getenv("COS_SECRET_ID")
    cos_secret_key: str | None = getenv("COS_SECRET_KEY")
    cos_region: str = getenv("COS_REGION", "ap-guangzhou")
    cos_bucket: str | None = getenv("COS_BUCKET")
    cos_scheme: str = getenv("COS_SCHEME", "https")
    # Exact HTTPS COS source hosts. Empty defaults to COS_BUCKET's endpoint.
    attachment_source_hosts: tuple[str, ...] = tuple(_csv_env(getenv("ATTACHMENT_SOURCE_HOSTS")))
    attachment_max_bytes: int = max(1, _int_env("ATTACHMENT_MAX_BYTES", 50 * 1024 * 1024))

    pdf_parsing_enabled: bool = _bool_env("PDF_PARSING_ENABLED", True)
    pdf_parsing_timeout_seconds: int = max(10, _int_env("PDF_PARSING_TIMEOUT_SECONDS", 120))
    document_parsing_enabled: bool = _bool_env("DOCUMENT_PARSING_ENABLED", pdf_parsing_enabled)
    document_parsing_timeout_seconds: int = max(10, _int_env("DOCUMENT_PARSING_TIMEOUT_SECONDS", pdf_parsing_timeout_seconds))
    document_parsing_office_command: str = getenv("DOCUMENT_PARSING_OFFICE_COMMAND", "libreoffice")

    ppt_generation_enabled: bool = _bool_env("PPT_GENERATION_ENABLED", True)
    ppt_upload_prefix: str = getenv("PPT_UPLOAD_PREFIX", "presentations")
    ppt_font_name: str = getenv("PPT_FONT_NAME", "Microsoft YaHei")
    ppt_preview_enabled: bool = _bool_env("PPT_PREVIEW_ENABLED", True)
    ppt_preview_command: str = getenv("PPT_PREVIEW_COMMAND", "libreoffice")
    ppt_preview_timeout_seconds: int = _int_env("PPT_PREVIEW_TIMEOUT_SECONDS", 90)

    image_generation_enabled: bool = _bool_env("IMAGE_GENERATION_ENABLED", False)
    # Any OpenAI-compatible image endpoint. No provider-specific environment
    # variables are required; vendor extensions are opt-in below.
    image_api_key: str | None = getenv("IMAGE_API_KEY")
    image_api_base_url: str = getenv("IMAGE_API_BASE_URL", "https://api.openai.com/v1")
    image_model: str = getenv("IMAGE_MODEL", "gpt-image-1")
    image_response_format: str | None = getenv("IMAGE_RESPONSE_FORMAT") or None
    image_output_extension: str = getenv("IMAGE_OUTPUT_EXTENSION", "png")
    image_default_size: str = getenv("IMAGE_DEFAULT_SIZE", "1024x1024")
    image_allowed_sizes: tuple[str, ...] = tuple(
        _csv_env(getenv("IMAGE_ALLOWED_SIZES"), "1024x1024,1536x1024,1024x1536")
    )
    image_aspect_ratio_sizes: dict[str, str] = _mapping_env(
        getenv("IMAGE_ASPECT_RATIO_SIZES"),
        "1:1=1024x1024,16:9=1536x1024,9:16=1024x1536",
    )
    image_default_watermark: bool = _bool_env("IMAGE_DEFAULT_WATERMARK", True)
    image_watermark_field: str | None = getenv("IMAGE_WATERMARK_FIELD") or None
    image_download_timeout_seconds: int = _int_env("IMAGE_DOWNLOAD_TIMEOUT_SECONDS", 120)
    image_request_timeout_seconds: int = max(1, _int_env("IMAGE_REQUEST_TIMEOUT_SECONDS", 600))
    image_upload_prefix: str = getenv("IMAGE_UPLOAD_PREFIX", "generated")
    image_upload_part_size_mb: int = _int_env("IMAGE_UPLOAD_PART_SIZE_MB", 10)
    image_upload_max_threads: int = _int_env("IMAGE_UPLOAD_MAX_THREADS", 5)
    image_upload_acl: str = getenv("IMAGE_UPLOAD_ACL", "public-read")

    video_generation_enabled: bool = _bool_env("VIDEO_GENERATION_ENABLED", False)
    # Keep existing deployment variable names for MiniMax-H3 migration.
    wan_i2v_base_url: str = getenv("WAN_I2V_BASE_URL", "http://10.1.80.12:9216")
    wan_i2v_base_urls: tuple[str, ...] = tuple(_csv_env(getenv("WAN_I2V_BASE_URLS")))
    # A single address may front multiple workers; separate URLs each supply one slot.
    wan_i2v_concurrency: int = max(1, min(4, _int_env("WAN_I2V_CONCURRENCY", 2)))
    wan_s2v_base_url: str = getenv("WAN_S2V_BASE_URL", "http://10.1.80.12:9216")
    video_upload_prefix: str = getenv("VIDEO_UPLOAD_PREFIX", "videos")
    video_max_download_bytes: int = max(1, _int_env("VIDEO_MAX_DOWNLOAD_BYTES", 512 * 1024 * 1024))



@lru_cache
def get_settings() -> Settings:
    return Settings()
