import json
from types import SimpleNamespace

import httpx
from langchain_core.utils.function_calling import convert_to_openai_tool
import pytest

from app import video_generation as video
from app.image_generation import ReferenceImage
from app.tool_sse import artifacts_from_tool_trace


class MemoryJobs:
    def __init__(self):
        self.rows = {}

    def reserve(self, scope, kind, base_url):
        for row in self.list(scope):
            if row['kind'] == kind and row['status'] in {'submitting', 'unknown', 'queued', 'processing'}:
                return row, False
        row = dict(scope, task_id=f'wan_{len(self.rows) + 1}', kind=kind, base_url=base_url,
                   video_id=None, status='submitting', details={}, delivery={})
        self.rows[row['task_id']] = row
        return row, True

    def get(self, scope, task_id):
        row = self.rows[task_id]
        if any(row[key] != scope[key] for key in ('user_id', 'thread_id')):
            raise ValueError('当前会话中未找到该视频任务')
        return row.copy()

    def list(self, scope):
        return [r.copy() for r in self.rows.values()
                if all(r[key] == scope[key] for key in ('user_id', 'thread_id'))]

    def update(self, scope, task_id, **values):
        self.get(scope, task_id)
        self.rows[task_id].update({k: v for k, v in values.items() if v is not None})
        return self.get(scope, task_id)


@pytest.fixture
def flow(monkeypatch):
    settings = SimpleNamespace(video_generation_enabled=True, cos_bucket='images-123', cos_secret_id='test',
        cos_secret_key='test', cos_region='ap-shanghai', image_upload_prefix='generated',
        wan_i2v_base_url='http://i2v.test:9016', wan_s2v_base_url='http://s2v.test:9116',
        video_upload_prefix='videos', video_max_download_bytes=1024)
    scope = dict(user_id='alice', thread_id='chat', run_id='run1')
    store = MemoryJobs()
    state = SimpleNamespace(calls=[], status='queued', submit_error=None, get_error=None, uploads=[],
                            content=b'\x00\x00\x00\x18ftypmp42' + b'video-bytes', mime='video/mp4')

    def job():
        result = dict(id='video_123', status=state.status, model='Wan2.2-I2V-A14B', seed=42)
        if state.status == 'completed':
            result.update(result=dict(width=544, height=720, frames=81, fps=16),
                          url='http://private.test/output/video_123.mp4')
        if state.status == 'failed':
            result['error'] = 'GPU failed'
        return result

    def handle(request):
        state.calls.append(request)
        if request.url.path == '/v1/files':
            return httpx.Response(200, json={'id': f'file_{len(state.calls)}'})
        if request.method == 'POST':
            if isinstance(state.submit_error, Exception):
                raise state.submit_error
            if state.submit_error:
                return httpx.Response(state.submit_error, json={'detail': 'queue full'})
            return httpx.Response(202, json=job())
        if request.url.path.endswith('/content'):
            return httpx.Response(200, content=state.content, headers={'content-type': state.mime})
        if state.get_error:
            raise state.get_error
        return httpx.Response(200, json=job())

    client_type = video.WanClient

    def client(base_url):
        result = client_type(base_url)
        result.http.close()
        result.http = httpx.Client(base_url=base_url + '/', transport=httpx.MockTransport(handle))
        return result

    monkeypatch.setattr(video, 'WanClient', client)
    monkeypatch.setattr(video, 'get_settings', lambda: settings)
    monkeypatch.setattr(video, 'execution_scope', lambda: scope)
    monkeypatch.setattr(video, 'VideoJobStore', lambda: store)
    monkeypatch.setattr(video, 'load_reference_images', lambda *_: [ReferenceImage('ref.png', 'image/png', b'image')])
    monkeypatch.setattr(video, '_read_workspace', lambda *_args, **_kwargs: b'audio')

    def upload(path, key):
        state.uploads.append((path.read_bytes(), key))
        return dict(url=f'https://cos.test/{key}', mime_type='video/mp4',
                    path='/workspace/generated/' + key, file_name=path.name, size_bytes=path.stat().st_size)

    monkeypatch.setattr(video, 'GeneratedMediaStore', lambda _settings: SimpleNamespace(upload=upload))
    return SimpleNamespace(settings=settings, scope=scope, store=store, state=state)


def submissions(flow):
    return [request for request in flow.state.calls if request.url.path == '/v1/videos']


def test_submit_once_and_resume_download_across_turns(flow):
    result = video.submit_image_video('/workspace/ref.png', '镜头缓慢推进')
    task_id = result['task_id']
    assert result['status'] == 'queued'
    assert video.submit_image_video('/workspace/ref.png')['task_id'] == task_id
    assert len(submissions(flow)) == 1
    payload = json.loads(submissions(flow)[0].content)
    assert payload['model'] == 'Wan2.2-I2V-A14B'
    assert payload['image'].startswith('file_')
    assert payload['frame_num'] == 81 and 'audio' not in payload and 'fps' not in payload
    assert video.get_video_status()['jobs'][0]['task_id'] == task_id
    # Config changes cannot move an existing job to a different server.
    flow.settings.wan_i2v_base_url = 'http://wrong.test'
    flow.scope['run_id'] = 'later-turn'
    flow.state.status = 'completed'
    finished = video.get_video_status(task_id, wait_seconds=0)
    assert finished['status'] == 'completed' and 'url' not in finished
    assert flow.state.calls[-1].url.host == 'i2v.test'
    delivered = video.download_video(task_id)
    assert delivered['status'] == 'succeeded'
    assert delivered['files'][0]['mime_type'] == 'video/mp4'
    assert delivered['files'][0]['path'].startswith('/workspace/generated/videos/')
    assert flow.state.uploads[0][0] == flow.state.content
    assert video.download_video(task_id) == delivered and len(flow.state.uploads) == 1
    assert video.get_video_status(task_id, 0)['status'] == 'completed'
    trace = dict(role='tool_callback', content=[dict(tool_name='download_video', result=delivered)])
    artifacts = artifacts_from_tool_trace(trace)
    assert len(artifacts) == 1 and artifacts[0]['type'] == 'file'
    assert artifacts[0]['metadata']['mime_type'] == 'video/mp4'


def test_s2v_uploads_both_inputs_to_same_service_and_covers_audio_by_default(flow):
    video.submit_audio_video('/workspace/ref.png', '/workspace/speech.wav')
    assert len(flow.state.calls) == 3
    assert all(request.url.host == 's2v.test' for request in flow.state.calls)
    payload = json.loads(submissions(flow)[0].content)
    assert payload['model'] == 'Wan2.2-S2V-14B'
    assert payload['image'] != payload['audio'] and payload['frame_num'] == 80
    assert 'num_clip' not in payload


@pytest.mark.parametrize('kind,options', [('i2v', {'frame_num': 80}), ('i2v', {'num_clip': 1}),
    ('i2v', {'size': '1024x704'}), ('s2v', {'frame_num': 81}), ('s2v', {'steps': 1}),
    ('i2v', {'seed': -1}), ('i2v', {'fps': 24}), ('i2v', {'steps': True})])
def test_invalid_parameters_never_upload_or_submit(flow, kind, options):
    with pytest.raises(ValueError):
        video._submit(kind, '/workspace/ref.png', '', '/workspace/speech.wav', options)
    assert flow.state.calls == [] and flow.store.rows == {}


@pytest.mark.parametrize('audio', ['/etc/passwd', '/workspace/../secret.wav', '/workspace/fake.txt',
    'https://127.0.0.1/speech.wav', '/workspace/link\\speech.wav'])
def test_invalid_audio_paths_never_reach_wan(flow, audio):
    with pytest.raises((ValueError, RuntimeError)):
        video.submit_audio_video('/workspace/ref.png', audio)
    assert flow.state.calls == []


@pytest.mark.parametrize('failure', [httpx.ReadTimeout('timeout'), 500])
def test_uncertain_post_is_durable_and_cannot_be_resubmitted(flow, failure):
    flow.state.submit_error = failure
    result = video.submit_image_video('/workspace/ref.png')
    assert result['status'] == 'unknown' and '禁止自动重提' in result['next_action']
    again = video.submit_image_video('/workspace/ref.png')
    assert again['task_id'] == result['task_id'] and len(submissions(flow)) == 1
    assert video.get_video_status(result['task_id'], 0)['status'] == 'unknown'


def test_explicit_queue_rejection_can_be_retried_later(flow):
    flow.state.submit_error = 429
    result = video.submit_image_video('/workspace/ref.png')
    assert result['status'] == 'failed' and '10–30' in result['next_action']
    flow.state.submit_error = None
    assert video.submit_image_video('/workspace/ref.png')['task_id'] != result['task_id']


def test_get_failure_keeps_job_and_service_affinity(flow):
    result = video.submit_image_video('/workspace/ref.png')
    flow.state.get_error = httpx.ReadTimeout('timeout')
    status = video.get_video_status(result['task_id'], 0)
    assert status['status'] == 'queued' and '禁止重新生成' in status['query_error']
    assert len(submissions(flow)) == 1


def test_poll_timeout_and_failed_inference_do_not_resubmit(flow, monkeypatch):
    result = video.submit_image_video('/workspace/ref.png')
    clock = iter([0, 0, 10])
    monkeypatch.setattr(video.time, 'monotonic', lambda: next(clock))
    monkeypatch.setattr(video.time, 'sleep', lambda _: None)
    assert video.get_video_status(result['task_id'], 10)['status'] == 'queued'
    flow.state.status = 'failed'
    monkeypatch.setattr(video.time, 'monotonic', lambda: 0)
    assert video.get_video_status(result['task_id'], 0)['error'] == 'GPU failed'
    assert len(submissions(flow)) == 1


def test_jobs_are_scoped_to_current_user_and_conversation(flow):
    task_id = video.submit_image_video('/workspace/ref.png')['task_id']
    flow.scope['user_id'] = 'bob'
    assert video.get_video_status()['jobs'] == []
    with pytest.raises(ValueError):
        video.download_video(task_id)


@pytest.mark.parametrize('problem', ['too_large', 'wrong_mime', 'bad_mp4'])
def test_failed_download_does_not_upload_or_regenerate(flow, problem):
    task_id = video.submit_image_video('/workspace/ref.png')['task_id']
    flow.state.status = 'completed'
    video.get_video_status(task_id, 0)
    if problem == 'too_large':
        flow.settings.video_max_download_bytes = 2
    elif problem == 'wrong_mime':
        flow.state.mime = 'application/json'
    else:
        flow.state.content = b'not a real video'
    with pytest.raises(ValueError):
        video.download_video(task_id)
    assert flow.state.uploads == [] and len(submissions(flow)) == 1
    assert flow.store.rows[task_id]['status'] == 'completed'


def test_tool_schemas_expose_options_and_video_tools_are_configurable(flow, monkeypatch):
    from app import tools
    monkeypatch.setattr(tools, 'get_settings', lambda: SimpleNamespace(
        video_generation_enabled=True, image_generation_enabled=False))
    names = {tool.__name__ for tool in tools.get_agent_tools()}
    assert {'submit_image_video', 'submit_audio_video', 'get_video_status', 'download_video'} <= names
    for tool in (video.submit_image_video, video.submit_audio_video, video.get_video_status, video.download_video):
        schema = convert_to_openai_tool(tool)
        assert schema['function']['name'] == tool.__name__
    monkeypatch.setattr(tools, 'get_settings', lambda: SimpleNamespace(
        video_generation_enabled=False, image_generation_enabled=False))
    assert 'submit_image_video' not in {tool.__name__ for tool in tools.get_agent_tools()}
