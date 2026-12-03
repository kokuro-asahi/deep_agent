"""Keep caller-supplied model credentials out of persisted errors and traces."""

from contextlib import contextmanager
from contextvars import ContextVar


_api_key: ContextVar[str | None] = ContextVar("request_model_api_key", default=None)


@contextmanager
def model_credentials(key):
    token = _api_key.set(key.get_secret_value() if key is not None else None)
    try:
        yield
    finally:
        _api_key.reset(token)


def redact_credentials(value):
    key = _api_key.get()
    if isinstance(value, str):
        return value.replace(key, "[REDACTED]") if key else value
    if isinstance(value, dict):
        return {name: redact_credentials(item) for name, item in value.items()}
    if isinstance(value, list):
        return [redact_credentials(item) for item in value]
    return value
