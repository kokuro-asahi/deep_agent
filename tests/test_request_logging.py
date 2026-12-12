import pytest
from fastapi import FastAPI, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.testclient import TestClient

from app.business_store import business_store
from app.errors import http_exception_handler, validation_exception_handler
from app.request_logging import request_log_middleware
from app.schemas import RunRequest


@pytest.mark.parametrize("failure", ["missing_user", "missing_connection", "unavailable_model"])
def test_rejections_are_logged_and_persisted_without_request_content(monkeypatch, caplog, failure):
    completed = []
    monkeypatch.setattr(business_store, "start_api_request_log", lambda **kwargs: 17)
    monkeypatch.setattr(business_store, "complete_api_request_log", lambda **kwargs: completed.append(kwargs))
    app = FastAPI()
    app.middleware("http")(request_log_middleware)
    app.add_exception_handler(RequestValidationError, validation_exception_handler)
    app.add_exception_handler(HTTPException, http_exception_handler)

    @app.post("/v1/runs")
    async def create_run(body: RunRequest):
        raise HTTPException(422, "所选模型不可用，请刷新模型列表后重试")

    body = {"user_id": "u", "thread_id": "t", "api_key": "private-test-key",
            "content": [{"type": "text", "text": "private-user-message"}]}
    if failure == "missing_user":
        body.pop("user_id")
    elif failure == "unavailable_model":
        body.pop("api_key")
    with TestClient(app) as client:
        response = client.post("/v1/runs", json=body, headers={"X-Request-ID": "diagnostic-test"})
    assert response.status_code == 422
    assert len(completed) == 1
    saved = completed[0]
    assert saved["log_id"] == 17
    assert saved["status_code"] == 422
    assert saved["status"] == "failed"
    if failure == "unavailable_model":
        assert "所选模型不可用" in saved["error"]["message"]
    else:
        assert saved["error"]["type"] == "RequestValidationError"
        assert saved["error"]["details"]
        if failure == "missing_user":
            assert saved["error"]["details"][0]["loc"] == ("body", "user_id")
        else:
            assert "api_key" in saved["error"]["details"][0]["msg"]
    assert "diagnostic-test" in caplog.text
    assert "request rejected" in caplog.text
    for private_value in ("private-test-key", "private-user-message"):
        assert private_value not in caplog.text + str(completed)
