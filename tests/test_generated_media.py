from contextlib import contextmanager
import hashlib
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
import pytest

from app.image_references import load_reference_images
from app.image_generation import ImageGenerationError
from app.sandbox.delivery import decode_artifact
from app.sandbox.generated import GeneratedMediaStore
from sandbox_helpers import sandbox


@pytest.fixture
def media(sandbox, monkeypatch, tmp_path):
    import langgraph.config
    from app.runtime import runtime
    from app.sandbox import backend, generated

    for key, value in dict(cos_bucket='legacy-public-123', cos_region='ap-guangzhou', cos_secret_id='test',
        cos_secret_key='test-only', sandbox_cos_bucket='private-123', sandbox_cos_region='ap-shanghai',
        sandbox_cos_path='mounted/{reuse_key}', image_upload_prefix='generated').items():
        setattr(sandbox.config, key, value)
    scope = dict(user_id='alice', thread_id='thread_owned', run_id='run1')
    with sandbox.manager.operation(scope) as handle:
        pass
    state = SimpleNamespace(scope=scope, sandbox=sandbox, handle=handle, objects={}, uploads=[], writes=[],
                            acls=[], visible=True, signatures=[], settings=sandbox.config)

    def key_for(path):
        return 'mounted/thread_owned/' + path.removeprefix('/workspace/')

    original_write = handle.files.write

    def write(path, content, **kwargs):
        state.writes.append(path)
        return original_write(path, content, **kwargs)

    handle.files.write = write

    def upload(**kwargs):
        assert kwargs['Bucket'] == 'private-123'
        state.uploads.append(kwargs)
        content = Path(kwargs['LocalFilePath']).read_bytes()
        state.objects[kwargs['Key']] = content
        if state.visible:
            path = '/workspace/' + kwargs['Key'].removeprefix('mounted/thread_owned/')
            original_write(path, content)

    def head(**kwargs):
        content = state.objects[kwargs['Key']]
        return {'Content-Length': str(len(content)), 'ETag': hashlib.md5(content).hexdigest()}

    def flush(handle):
        for path in handle.directory.rglob('*'):
            if path.is_file() and not path.is_symlink():
                state.objects[key_for('/workspace/' + path.relative_to(handle.directory).as_posix())] = path.read_bytes()

    def presign(**kwargs):
        state.signatures.append(kwargs)
        return 'https://private-123.cos.ap-shanghai.myqcloud.com/media?signature=' + str(len(state.signatures))

    state.client = SimpleNamespace(upload_file=upload, head_object=head, get_presigned_download_url=presign,
        put_object_acl=lambda **kwargs: state.acls.append(kwargs))

    def client(_settings, *, region):
        assert region == 'ap-shanghai'
        return state.client

    monkeypatch.setattr(generated, 'cos_client', client)
    monkeypatch.setattr(sandbox.provider, 'flush', flush)
    monkeypatch.setattr(runtime, 'get_sandbox_manager', lambda: sandbox.manager)
    monkeypatch.setattr(backend, 'execution_scope', lambda: scope)
    monkeypatch.setattr(backend, 'selected_skills_backend', lambda *args: (None, ()))
    monkeypatch.setattr(langgraph.config, 'get_config', lambda: {'configurable': {}})
    monkeypatch.setattr('app.object_storage.upload_file', lambda *_a, **_kw: pytest.fail('Unexpected public upload'))
    buffer = BytesIO()
    Image.new('RGB', (64, 64), 'blue').save(buffer, 'PNG')
    state.image = tmp_path / 'generated.png'
    state.image.write_bytes(buffer.getvalue())
    state.storage = GeneratedMediaStore(sandbox.config)
    return state


def descriptor(media, url):
    return decode_artifact(media.settings, url.split('/')[-2])


def test_private_upload_uses_bound_mount_and_returns_readable_workspace_path(media):
    result = media.storage.upload(media.image, 'images/img_abc/generated-1.png')
    assert result['path'] == '/workspace/generated/images/img_abc/generated-1.png'
    upload = media.uploads[0]
    assert upload['Bucket'] == 'private-123' and upload['ACL'] == 'private'
    assert upload['Key'] == 'mounted/thread_owned/generated/images/img_abc/generated-1.png'
    assert media.handle.files.read(result['path']) == media.image.read_bytes()
    assert media.writes == []  # A visible COS upload does not need a second copy.
    download = descriptor(media, result['url'])
    preview = descriptor(media, result['preview_url'])
    assert download['user_id'] == 'alice' and download['thread_id'] == 'thread_owned'
    assert not download.get('inline') and preview['inline'] is True
    assert download['etag'] == preview['etag']
    assert media.acls == [dict(Bucket='private-123', Key=upload['Key'], ACL='private')]


def test_negative_mount_cache_is_repaired_before_returning_a_path(media):
    media.visible = False
    result = media.storage.upload(media.image, 'images/img_abc/generated-1.png')
    assert media.writes == [result['path']]
    assert media.handle.files.read(result['path']) == media.image.read_bytes()
    assert len(media.uploads) == 1


def test_generated_image_can_be_reused_by_path_or_signed_link_only_in_same_session(media):
    result = media.storage.upload(media.image, 'images/img_abc/generated-1.png')
    for value in (result['path'], result['url'], result['preview_url']):
        assert load_reference_images(media.settings, [value])[0].content == media.image.read_bytes()
    media.scope.update(user_id='bob', thread_id='other', run_id='run2')
    with pytest.raises(ImageGenerationError):
        load_reference_images(media.settings, [result['url']])
    with pytest.raises(ImageGenerationError):
        load_reference_images(media.settings, [result['path']])


@pytest.mark.parametrize('path', ['/workspace/image.png', '../images/image.png', 'images/../../secret.png',
                                'images/a\\b.png', 'images/a\nb.png', 'other/image.png'])
def test_bad_generated_paths_never_upload(media, path):
    with pytest.raises(ValueError):
        media.storage.upload(media.image, path)
    assert media.uploads == []


def test_symlink_in_output_directory_is_rejected_before_upload(media, tmp_path):
    (media.handle.directory / 'generated').symlink_to(tmp_path / 'outside')
    with pytest.raises(ValueError):
        media.storage.upload(media.image, 'images/img_abc/generated-1.png')
    assert media.uploads == []


def test_child_generated_images_stay_inside_task_directory_and_recheck_lease(media):
    active = True

    @contextmanager
    def operation(path, *, write):
        assert path == directory + '/generated' and write
        if not active:
            raise PermissionError('Task cancelled')
        yield SimpleNamespace(sandbox=media.handle)

    directory = '/workspace/subtasks/sub_abc'
    workspace = SimpleNamespace(scope=media.scope, manager=media.sandbox.manager, directory=directory,
        skill_files=(), _operation=operation,
        _path=lambda path, **kwargs: path if path.startswith(directory + '/') else pytest.fail('Task escaped'))
    store = GeneratedMediaStore(media.settings, workspace=workspace)
    result = store.upload(media.image, 'images/img_abc/generated-1.png')
    assert result['path'].startswith(directory + '/generated/images/')
    active = False
    with pytest.raises(ValueError):
        store.upload(media.image, 'images/img_def/generated-1.png')
    assert len(media.uploads) == 1


def test_authenticated_preview_refreshes_signatures_and_download_stays_attachment(media, monkeypatch):
    from app.api import artifacts
    from app.auth import get_current_user
    from app.schemas import CurrentUser

    result = media.storage.upload(media.image, 'images/img_abc/generated-1.png')
    monkeypatch.setattr(artifacts, 'get_settings', lambda: media.settings)
    monkeypatch.setattr(artifacts, 'cos_client', lambda *args, **kwargs: media.client)
    monkeypatch.setattr(artifacts.business_store, 'get_thread', lambda *args: {'thread_id': 'thread_owned'})
    app = FastAPI()
    app.include_router(artifacts.router)
    app.dependency_overrides[get_current_user] = lambda: CurrentUser(
        user_id='alice', username='alice', access_level=1, is_admin=False)
    with TestClient(app) as client:
        for _ in range(2):
            assert client.get(result['preview_url'], follow_redirects=False).status_code == 307
        assert len(media.signatures) == 2
        assert media.signatures[0]['Params']['response-content-disposition'].startswith('inline;')
        assert media.signatures[0]['Params']['response-content-type'] == 'image/png'
        assert client.get(result['url'], follow_redirects=False).status_code == 307
        assert media.signatures[-1]['Params']['response-content-disposition'].startswith('attachment;')
        app.dependency_overrides[get_current_user] = lambda: CurrentUser(
            user_id='bob', username='bob', access_level=1, is_admin=False)
        assert client.get(result['preview_url'], follow_redirects=False).status_code == 404
        assert len(media.signatures) == 3


def test_image_tool_returns_workspace_metadata_instead_of_public_url(media, monkeypatch):
    from app.config import Settings
    from app.image_generation import GeneratedImage, ImageGenerationService

    settings = Settings()
    for key, value in vars(media.settings).items():
        setattr(settings, key, value)
    settings.image_generation_enabled = True
    settings.image_api_key = 'test'
    settings.image_default_size = '1024x1024'
    settings.image_allowed_sizes = ('1024x1024',)
    service = ImageGenerationService(settings, media_store=media.storage)
    monkeypatch.setattr(service, '_generate_images', lambda *args, **kwargs: [
        GeneratedImage('.png', content=media.image.read_bytes())])
    result = service.generate_and_upload('一张蓝色图片')['images'][0]
    assert result['path'].startswith('/workspace/generated/images/img_')
    assert result['url'].startswith('/v1/artifacts/sandbox/')
    assert result['preview_url'] != result['url']


def test_public_generated_media_links_work_without_login(media, monkeypatch):
    from app.api import artifacts, public

    result = media.storage.upload(media.image, 'images/img_abc/generated-1.png')
    monkeypatch.setattr(artifacts, 'get_settings', lambda: media.settings)
    monkeypatch.setattr(artifacts, 'cos_client', lambda *args, **kwargs: media.client)
    monkeypatch.setattr(artifacts.business_store, 'get_thread', lambda *args: {'thread_id': 'thread_owned'})
    app = FastAPI()
    app.include_router(public.router)
    with TestClient(app) as client:
        assert client.get(result['preview_url'], follow_redirects=False).status_code == 307
        assert media.signatures[-1]['Params']['response-content-disposition'].startswith('inline;')
        assert client.get(result['url'], follow_redirects=False).status_code == 307
        assert media.signatures[-1]['Params']['response-content-disposition'].startswith('attachment;')
