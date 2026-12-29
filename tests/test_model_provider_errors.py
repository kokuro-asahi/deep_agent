import httpx
import pytest
from openai import APIConnectionError, APIStatusError, APITimeoutError
from pydantic import SecretStr

from app.credential_redaction import model_credentials
from app.errors import classify_run_error
from app.schemas import RunResponse
from app.sse import encode_sse


@pytest.mark.parametrize('status,expected,retryable', [
    (400, '请求参数无效', False), (401, '认证失败', False),
    (403, '拒绝访问', False), (404, '模型或接口不存在', False),
    (408, '响应超时', True), (413, '内容过大', False),
    (422, '请求参数无效', False), (429, '当前请求较多', True),
    (500, '暂时异常', True), (503, '暂时异常', True),
])
def test_provider_status_has_actionable_message_and_correct_retryability(status, expected, retryable):
    response = httpx.Response(status, request=httpx.Request('POST', 'https://gateway.invalid/v1/chat/completions'))
    # The provider's validation error must not be misclassified as a tool error.
    error = classify_run_error(APIStatusError('unsupported tools field', response=response, body=None))
    assert error['code'] == 'MODEL_PROVIDER_FAILED'
    assert error['retryable'] is retryable
    assert f'HTTP {status}' not in error['message']
    assert expected in error['message']
    assert 'unsupported tools field' not in error['message']


@pytest.mark.parametrize('exception,expected', [
    (APITimeoutError, '响应超时'), (APIConnectionError, '无法连接模型服务'),
])
def test_provider_transport_failures_explain_recovery(exception, expected):
    error = classify_run_error(exception(request=httpx.Request('POST', 'https://gateway.invalid')))
    assert error['code'] == 'MODEL_PROVIDER_FAILED'
    assert error['retryable'] is True
    assert expected in error['message']


def test_friendly_error_survives_json_and_stream_contracts_without_leaking_key():
    response = httpx.Response(400, request=httpx.Request('POST', 'https://gateway.invalid'))
    with model_credentials(SecretStr('private-caller-key')):
        error = classify_run_error(APIStatusError('invalid enable_thinking; key=private-caller-key',
                                                  response=response, body=None))
    result = RunResponse(run_id='r1', user_id='u', thread_id='t', status='failed', error=error)
    assert result.model_dump()['error'] == error
    assert 'private-caller-key' not in result.model_dump_json()
    assert '上游错误' not in error['message']
    stream = encode_sse('run.failed', {'run_id': 'r1', 'error': error})
    assert '请求参数无效' in stream
    assert 'enable_thinking' not in stream
