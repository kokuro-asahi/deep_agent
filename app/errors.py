from enum import Enum
import logging
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request as UrlRequest, urlopen

from fastapi import HTTPException, Request as FastAPIRequest
from fastapi.exceptions import RequestValidationError
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from langchain_core.exceptions import ModelRefusalError
from openai import APIConnectionError, APIError, APIStatusError, APITimeoutError
from app.credential_redaction import redact_credentials
from app.observability import current_request_id


logger = logging.getLogger("app.request")

try:
    from psycopg import Error as PsycopgError
except ImportError:  # pragma: no cover - optional in lightweight test environments
    PsycopgError = None


class ErrorCode(str, Enum):
    VALIDATION_FAILED = "VALIDATION_FAILED"
    THREAD_NOT_FOUND = "THREAD_NOT_FOUND"
    IMAGE_DOWNLOAD_FAILED = "IMAGE_DOWNLOAD_FAILED"
    ATTACHMENT_IMPORT_FAILED = "ATTACHMENT_IMPORT_FAILED"
    ATTACHMENT_UPLOAD_FAILED = "ATTACHMENT_UPLOAD_FAILED"
    DOCUMENT_PARSE_FAILED = "DOCUMENT_PARSE_FAILED"
    MODEL_PROVIDER_FAILED = "MODEL_PROVIDER_FAILED"
    TOOL_CALL_FAILED = "TOOL_CALL_FAILED"
    DB_OPERATION_FAILED = "DB_OPERATION_FAILED"
    AGENT_RUN_FAILED = "AGENT_RUN_FAILED"
    SESSION_BUSY = "SESSION_BUSY"
    SANDBOX_UNAVAILABLE = "SANDBOX_UNAVAILABLE"


DEFAULT_ERROR_MESSAGES = {
    ErrorCode.VALIDATION_FAILED: "请求参数校验失败",
    ErrorCode.THREAD_NOT_FOUND: "会话不存在",
    ErrorCode.IMAGE_DOWNLOAD_FAILED: "图片下载失败",
    ErrorCode.ATTACHMENT_IMPORT_FAILED: "附件导入失败",
    ErrorCode.ATTACHMENT_UPLOAD_FAILED: "附件上传失败",
    ErrorCode.DOCUMENT_PARSE_FAILED: "文档解析失败",
    ErrorCode.MODEL_PROVIDER_FAILED: "模型服务调用失败",
    ErrorCode.TOOL_CALL_FAILED: "工具调用失败",
    ErrorCode.DB_OPERATION_FAILED: "数据存储失败",
    ErrorCode.AGENT_RUN_FAILED: "Agent 执行失败",
    ErrorCode.SESSION_BUSY: "当前会话正在执行，请等待完成后再提交",
    ErrorCode.SANDBOX_UNAVAILABLE: "沙箱暂时不可用",
}


class AppError(Exception):
    def __init__(self, code: ErrorCode, message: str | None = None, retryable: bool = False):
        self.code = code
        self.message = message or DEFAULT_ERROR_MESSAGES[code]
        self.retryable = retryable
        super().__init__(self.message)

    def to_error_info(self) -> dict[str, Any]:
        return error_info(self.code, self.message, self.retryable)


def error_info(code: ErrorCode, message: str | None = None, retryable: bool = False) -> dict[str, Any]:
    return {
        "code": code.value,
        "message": redact_credentials(message or DEFAULT_ERROR_MESSAGES[code]),
        "retryable": retryable,
    }


def raise_thread_not_found() -> None:
    raise HTTPException(status_code=404, detail={"error": error_info(ErrorCode.THREAD_NOT_FOUND)})


def _model_provider_error(exc: Exception) -> dict[str, Any]:
    status = exc.status_code if isinstance(exc, APIStatusError) else None
    retryable = status is None or status in {408, 429} or status >= 500
    if isinstance(exc, APITimeoutError) or status == 408:
        explanation = "模型服务响应超时，请稍后重试。"
    elif isinstance(exc, APIConnectionError):
        explanation = "无法连接模型服务，请检查 API 地址和网络连接后重试。"
    elif status in {400, 422}:
        explanation = ("请求参数无效或包含模型服务不支持的字段。请核对模型名称和参数格式"
                       "（如思考设置、工具调用和流式参数），修改配置后再试。")
    elif status == 401:
        explanation = "模型服务认证失败，请检查 API Key 是否正确或已过期。"
    elif status == 403:
        explanation = "模型服务拒绝访问，请检查 API Key 的模型访问权限。"
    elif status == 404:
        explanation = "模型或接口不存在，请检查模型名称和 API 基础地址。"
    elif status == 413:
        explanation = "发送给模型的内容过大，请减少输入内容或附件后再试。"
    elif status == 429:
        explanation = "模型服务限流或额度不足，请稍后重试，并检查调用额度。"
    elif status is not None and status >= 500:
        explanation = "模型服务暂时异常，请稍后重试，或联系模型服务维护人员。"
    else:
        explanation = "模型服务调用失败，请根据上游错误检查模型配置或联系模型服务维护人员。"
    heading = "模型调用失败" + (f"（HTTP {status}）" if status is not None else "")
    return error_info(ErrorCode.MODEL_PROVIDER_FAILED,
                      f"{heading}：{explanation}\n上游错误：{exc}", retryable=retryable)


def classify_run_error(exc: Exception) -> dict[str, Any]:
    if isinstance(exc, AppError):
        return exc.to_error_info()

    # DeepAgents 0.7.33+ raises explicit provider refusals. Retrying the same
    # request will not fix a refusal, even when its text mentions a tool.
    if isinstance(exc, ModelRefusalError):
        return error_info(ErrorCode.MODEL_PROVIDER_FAILED, str(exc), retryable=False)

    # Check the SDK type before text heuristics: provider validation errors may
    # mention tools or a database without being failures of those components.
    if isinstance(exc, APIError):
        return _model_provider_error(exc)

    module = exc.__class__.__module__.lower()
    class_name = exc.__class__.__name__.lower()
    message = str(exc)
    message_lower = message.lower()

    if (PsycopgError and isinstance(exc, PsycopgError)) or "psycopg" in module or "database" in message_lower:
        return error_info(ErrorCode.DB_OPERATION_FAILED, message, retryable=True)
    if "tool" in class_name or "tool" in message_lower or "博查" in message:
        return error_info(ErrorCode.TOOL_CALL_FAILED, message, retryable=True)
    if "openai" in module or "langchain" in module or "dashscope" in message_lower or "model" in message_lower:
        return _model_provider_error(exc)
    return error_info(ErrorCode.AGENT_RUN_FAILED, message, retryable=True)


def validate_image_inputs(content: list[dict[str, Any]]) -> None:
    for block in content:
        if block.get("type") != "image":
            continue
        if block.get("_model_url"):
            continue  # Backend-validated imported image, supplied inline to the model.
        url = block.get("url", "")
        parsed = urlparse(url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise AppError(ErrorCode.IMAGE_DOWNLOAD_FAILED, "图片 URL 无效", retryable=False)


def preflight_image_downloads(content: list[dict[str, Any]]) -> None:
    validate_image_inputs(content)
    for block in content:
        if block.get("type") != "image":
            continue
        if block.get("_model_url"):
            continue
        url = block.get("url", "")
        try:
            request = UrlRequest(
                url,
                headers={
                    "Range": "bytes=0-0",
                    "User-Agent": "deepagent-interface/0.1",
                },
                method="GET",
            )
            with urlopen(request, timeout=10) as response:
                response.read(1)
        except HTTPError as exc:
            raise AppError(
                ErrorCode.IMAGE_DOWNLOAD_FAILED,
                f"图片下载失败：HTTP {exc.code}",
                retryable=exc.code >= 500 or exc.code in {408, 429},
            ) from exc
        except (TimeoutError, URLError) as exc:
            raise AppError(ErrorCode.IMAGE_DOWNLOAD_FAILED, DEFAULT_ERROR_MESSAGES[ErrorCode.IMAGE_DOWNLOAD_FAILED], True) from exc
        except Exception as exc:
            raise AppError(ErrorCode.IMAGE_DOWNLOAD_FAILED, DEFAULT_ERROR_MESSAGES[ErrorCode.IMAGE_DOWNLOAD_FAILED], True) from exc


async def http_exception_handler(request: FastAPIRequest, exc: HTTPException) -> JSONResponse:
    if exc.status_code == 422:
        _log_rejected_request(request, {"type": "HTTPException", "message": str(exc.detail)})
    if isinstance(exc.detail, dict) and "error" in exc.detail:
        return JSONResponse(status_code=exc.status_code, content=exc.detail)
    if exc.status_code == 404 and "thread" in str(exc.detail).lower():
        return JSONResponse(
            status_code=404,
            content={"error": error_info(ErrorCode.THREAD_NOT_FOUND, str(exc.detail) or None)},
        )
    return JSONResponse(
        status_code=exc.status_code,
        content={"error": error_info(ErrorCode.AGENT_RUN_FAILED, str(exc.detail) or None)},
    )


async def validation_exception_handler(request: FastAPIRequest, exc: RequestValidationError) -> JSONResponse:
    # Exclude input and ctx: both may contain credentials or request content.
    _log_rejected_request(request, {
        "type": "RequestValidationError",
        "details": [{key: value for key, value in error.items() if key in {"loc", "type", "msg"}}
                    for error in exc.errors()],
    })
    return JSONResponse(
        status_code=422,
        content={
            "error": error_info(ErrorCode.VALIDATION_FAILED),
            "details": jsonable_encoder([{key: value for key, value in error.items() if key != "input"} for error in exc.errors()]),
        },
    )


def _log_rejected_request(request: FastAPIRequest, error: dict[str, Any]) -> None:
    error = redact_credentials(error)
    request.state.request_error = error
    logger.warning("request rejected: request_id=%s method=%s path=%s status=422 error=%s",
                   current_request_id(), request.method, request.url.path, error)


async def unhandled_exception_handler(request: FastAPIRequest, exc: Exception) -> JSONResponse:
    return JSONResponse(status_code=500, content={"error": classify_run_error(exc)})
