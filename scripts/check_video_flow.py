"""Exercise the real agent: attachment import -> MiniMax-H3 inference -> MP4 delivery.

Creates a diagnostic account and retires only its own sandbox/account afterwards.
Uses two inference steps and a four-second clip; generated output is retained for review.
This script performs real generation. It never automatically retries submissions.
"""

import argparse
from io import BytesIO
import json
import logging
from pathlib import Path
import secrets
import sys
from urllib.parse import unquote, urlsplit
from uuid import uuid4


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def main():
    import httpx
    from fastapi.testclient import TestClient
    from PIL import Image, ImageDraw
    from app.business_store import business_store
    from app.config import get_settings
    from app.main import create_app
    from app.object_storage import cos_client
    from app.runtime import runtime
    from app.sandbox.store import SandboxStore

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--kind', choices=['i2v', 's2v'], default='i2v')
    parser.add_argument('--image', type=Path)
    parser.add_argument('--audio', type=Path, help='Required for s2v; reference audio')
    parser.add_argument('--output-dir', type=Path, required=True)
    args = parser.parse_args()
    if args.kind == 's2v' and not args.audio:
        parser.error('--audio is required for s2v')
    args.output_dir.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(level=logging.WARNING)
    for logger in ('httpx', 'httpcore', 'qcloud_cos', 'e2b'):
        logging.getLogger(logger).setLevel(logging.WARNING)
    settings = get_settings()
    settings.subagents_enabled = False
    settings.sandbox_ttl_seconds = 300
    settings.attachment_source_hosts = (f'{settings.cos_bucket}.cos.{settings.cos_region}.myqcloud.com',)
    report = {'kind': args.kind, 'checks': []}
    source_keys = []
    user_id = thread_id = None

    def require(value, message):
        if not value:
            raise RuntimeError(message)

    def record(check, **details):
        item = dict(check=check, status='passed', **details)
        report['checks'].append(item)
        print(json.dumps(item, ensure_ascii=False), flush=True)

    with TestClient(create_app()) as client:
        try:
            if args.image:
                image_data = args.image.read_bytes()
            else:
                image = Image.new('RGB', (384, 256), '#caddeb')
                drawing = ImageDraw.Draw(image)
                drawing.ellipse((104, 36, 280, 212), fill='#ffd7a8', outline='#4f4842', width=4)
                drawing.ellipse((146, 94, 160, 108), fill='#333333')
                drawing.ellipse((224, 94, 238, 108), fill='#333333')
                drawing.arc((150, 106, 234, 166), 0, 180, fill='#333333', width=4)
                buffer = BytesIO()
                image.save(buffer, 'PNG')
                image_data = buffer.getvalue()
            password = secrets.token_urlsafe(24)
            account = business_store.create_account(dict(username='video_check_' + uuid4().hex[:12],
                password=password, access_level=1, is_admin=False, is_active=True))
            user_id = account['user_id']
            require(client.post('/_ui/v1/auth/login', json=dict(username=account['username'], password=password)).status_code == 200,
                    'Diagnostic login failed')
            blocks = []
            inputs = [('reference.png', image_data, 'image/png')]
            if args.audio:
                inputs.append((args.audio.name, args.audio.read_bytes(), 'application/octet-stream'))
            for name, content, mime in inputs:
                response = client.post('/_ui/v1/attachments', files={'file': (name, content, mime)})
                require(response.status_code == 201, f'Attachment upload failed: {response.status_code}')
                block = response.json()
                source_keys.append(unquote(urlsplit(block['url']).path).lstrip('/'))
                blocks.append(block)
            record('attachments', count=len(blocks))
            prompt = ('请实际生成一个测试视频，用我上传的图片作为视觉参考，镜头保持稳定，人物微微转头。'
                      '这是接口验收，请只生成一次，务必设置 steps=2、seconds=4、aspect_ratio=16:9、'
                      'seed=42、request_key=video-check-v1。')
            if args.kind == 's2v':
                prompt += '调用 submit_audio_video，使用上传的音频作为声音参考。'
            prompt += '提交后继续等待该任务完成并交付 MP4 文件，不要只提供提示词。'
            response = client.post('/_ui/v1/runs', json=dict(agent_role='general_assistant', stream=False,
                content=[dict(type='text', text=prompt), *blocks]))
            result = response.json()
            thread_id = result.get('thread_id')
            report['thread_id'] = thread_id
            require(response.status_code == 200 and result.get('status') == 'completed', 'Agent run did not complete')
            artifacts = [item for item in result.get('artifacts', [])
                         if item.get('metadata', {}).get('mime_type') == 'video/mp4']
            require(artifacts, 'Agent did not deliver an MP4 artifact')
            with business_store.connection() as conn:
                jobs = conn.execute('SELECT task_id,kind,status,video_id FROM agent_video_jobs '
                                    'WHERE user_id=%s AND thread_id=%s', (user_id, thread_id)).fetchall()
                traces = conn.execute("SELECT content FROM agent_messages WHERE run_id=%s AND role='tool_call'",
                                      (result['run_id'],)).fetchall()
            calls = [call for row in traces for call in row['content']]
            submissions = [call for call in calls if call.get('tool_name') in {'submit_image_video', 'submit_audio_video'}]
            require(len(jobs) == 1 and jobs[0]['status'] == 'completed' and jobs[0]['kind'] == args.kind,
                    'Expected one completed durable job')
            require(len(submissions) == 1, 'Expected exactly one submission tool call')
            arguments = submissions[0]['arguments']
            if isinstance(arguments, str):
                arguments = json.loads(arguments)
            require(arguments.get('parameters', {}).get('steps') == 2, 'Agent ignored low-cost smoke parameters')
            require(arguments.get('image', '').startswith('/workspace/uploads/'), 'Agent did not use imported media')
            record('agent_generation', task_id=jobs[0]['task_id'], video_id=jobs[0]['video_id'],
                   tools=[call.get('tool_name') for call in calls])
            item = artifacts[0]['metadata']
            require(item.get('path', '').startswith('/workspace/generated/videos/'), 'Video is not in workspace')
            listing = client.get(f'/_ui/v1/threads/{thread_id}/files', params={'path': str(Path(item['path']).parent)})
            require(listing.status_code == 200 and any(entry['path'] == item['path']
                    for entry in listing.json()['entries']), 'Video is missing from workspace file list')
            redirect = client.get(item['url'], follow_redirects=False)
            require(redirect.status_code == 307, 'Authenticated video download failed')
            with httpx.Client(timeout=120, trust_env=False, follow_redirects=False) as download:
                response = download.get(redirect.headers['location'])
                require(response.status_code == 200 and response.content[4:8] == b'ftyp', 'COS MP4 download failed')
                path = args.output_dir / f'{args.kind}.mp4'
                path.write_bytes(response.content)
            record('delivery', output_file=str(path.resolve()), workspace_path=item['path'], size_bytes=path.stat().st_size)
        finally:
            for key in source_keys:
                cos_client(settings).delete_object(Bucket=settings.cos_bucket, Key=key)
            if user_id and thread_id:
                store = SandboxStore()
                row = store.get(user_id, thread_id)
                if row and row['sandbox_id'] and row['status'] != 'absent':
                    runtime.get_sandbox_manager().provider.kill(row['sandbox_id'])
                    store.state(dict(user_id=user_id, thread_id=thread_id), row['sandbox_id'], 'absent')
            if user_id:
                with business_store.connection() as conn:
                    conn.execute('UPDATE app_users SET is_active=false WHERE user_id=%s', (user_id,))
                    conn.commit()
            record('cleanup')
            (args.output_dir / 'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        # Do not print SDK tracebacks containing connection credentials or signed URLs.
        print(json.dumps(dict(status='failed', error_type=type(exc).__name__,
            message=str(exc) if isinstance(exc, RuntimeError) else 'See the diagnostic report and server run logs'),
            ensure_ascii=False), flush=True)
        sys.exit(1)
