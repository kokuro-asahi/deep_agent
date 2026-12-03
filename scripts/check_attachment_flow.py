"""Exercise real frontend-COS -> backend -> sandbox -> model attachment handling.

Uses the configured COS credentials (or FRONTEND_COS_SECRET_ID/SECRET_KEY for
the simulated frontend). Creates a dedicated test login and session, uploads
small generated text/image fixtures, and retires only its own AGS instance.
No signed URLs, login tokens, passwords or cloud credentials enter the report.
"""

import argparse
import copy
from datetime import datetime, timezone
import hashlib
from io import BytesIO
import json
import logging
import os
from pathlib import Path
import secrets
import sys
from urllib.parse import unquote, urlsplit
from uuid import uuid4


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def main():
    from fastapi.testclient import TestClient
    from PIL import Image, ImageDraw

    from app.config import get_settings
    from app.object_storage import cos_client
    from app.sandbox.delivery import mounted_storage
    from app.sandbox.store import SandboxStore

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-bucket", help="Frontend test bucket; defaults to COS_BUCKET.")
    parser.add_argument("--source-region", help="Frontend bucket region; defaults to COS_REGION.")
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--cleanup-source", action="store_true", help="Delete only fixtures uploaded by this run.")
    parser.add_argument("--via-upload-api", action="store_true", help="Use the bundled frontend's multipart upload endpoint.")
    args = parser.parse_args()
    # Third-party HTTP INFO/DEBUG messages can include signed query strings.
    logging.basicConfig(level=logging.WARNING)
    for name in ("httpx", "httpcore", "qcloud_cos", "e2b"):
        logging.getLogger(name).setLevel(logging.WARNING)
    settings = get_settings()
    settings.sandbox_ttl_seconds = 300
    settings.subagents_enabled = False  # Do not pick up other sessions' queued tasks.
    frontend = copy.copy(settings)
    frontend.cos_bucket = args.source_bucket or settings.cos_bucket
    frontend.cos_region = args.source_region or settings.cos_region
    frontend.cos_secret_id = os.getenv("FRONTEND_COS_SECRET_ID") or settings.cos_secret_id
    frontend.cos_secret_key = os.getenv("FRONTEND_COS_SECRET_KEY") or settings.cos_secret_key
    source_host = f"{frontend.cos_bucket}.cos.{frontend.cos_region}.myqcloud.com"
    settings.attachment_source_hosts = (source_host,)
    destination_bucket, destination_region = mounted_storage(settings)
    if frontend.cos_bucket == destination_bucket:
        parser.error("The diagnostic requires two different source and destination buckets")
    if args.via_upload_api and (frontend.cos_bucket, frontend.cos_region) != (settings.cos_bucket, settings.cos_region):
        parser.error("--via-upload-api uses the configured COS_BUCKET and COS_REGION")

    from app.business_store import business_store
    from app.main import create_app
    from app.runtime import runtime

    test_id = uuid4().hex
    code = secrets.token_hex(6).upper()
    next_code = secrets.token_hex(6).upper()
    checks = []
    report = dict(started_at=datetime.now(timezone.utc).isoformat(), test_id=test_id,
        source_bucket=frontend.cos_bucket, destination_bucket=destination_bucket, checks=checks)
    source_keys = []
    user_id = thread_id = None
    stage = "configuration"

    def record(name, **details):
        item = dict(check=name, status="passed", **details)
        checks.append(item)
        print(json.dumps(item, ensure_ascii=False), flush=True)

    def require(condition, message):
        if not condition:
            raise RuntimeError(message)

    def upload(name, data, mime, api_client=None):
        if args.via_upload_api:
            response = api_client.post("/_ui/v1/attachments", files={"file": (name, data, mime)})
            require(response.status_code == 201, f"Bundled upload HTTP status {response.status_code}")
            block = response.json()
            source_keys.append(unquote(urlsplit(block["url"]).path).lstrip("/"))
            return block
        key = f"attachment-flow-check/{test_id}/{name}"
        source_client.put_object(Bucket=frontend.cos_bucket, Key=key, Body=data,
                                 ContentType=mime, ACL="private")
        source_keys.append(key)
        return dict(type="image" if mime.startswith("image/") else "file",
                    url=source_client.get_presigned_download_url(
                        Bucket=frontend.cos_bucket, Key=key, Expired=1800),
                    file_name=name, mime_type=mime, size_bytes=len(data),
                    source_file_id=f"{test_id}:{name}")

    def imported_from_history(client):
        response = client.get(f"/_ui/v1/threads/{thread_id}/messages", params={"page_size": 100})
        require(response.status_code == 200, "Cannot read persisted conversation")
        payload = response.json()
        require("q-signature" not in json.dumps(payload), "Source signature leaked into history")
        return [block for message in payload["messages"] for block in (message.get("user") or {}).get("content", [])
                if block.get("attachment_id")]

    def delivered_content(client, url):
        response = client.get(url, follow_redirects=False)
        if response.status_code == 307:
            import httpx
            with httpx.Client(trust_env=False, follow_redirects=False) as download:
                response = download.get(response.headers["location"])
        require(response.status_code == 200, f"Attachment download HTTP status {response.status_code}")
        return response.content

    def retire():
        if not user_id or not thread_id:
            return
        store = SandboxStore()
        row = store.get(user_id, thread_id)
        if row and row["sandbox_id"] and row["status"] != "absent":
            runtime.get_sandbox_manager().provider.kill(row["sandbox_id"])
            store.state(dict(user_id=user_id, thread_id=thread_id), row["sandbox_id"], "absent")

    try:
        source_client = cos_client(frontend, region=frontend.cos_region)
        own_client = cos_client(settings, region=destination_region)
        source_client.head_bucket(Bucket=frontend.cos_bucket)
        own_client.head_bucket(Bucket=destination_bucket)
        record(stage)
        stage = "frontend_upload"
        text = f"附件验收资料\n项目：海边音乐节\n预算：32000 元\n验收码：{code}\n".encode()
        image = Image.new("RGB", (480, 260), "white")
        draw = ImageDraw.Draw(image)
        draw.ellipse((40, 60, 170, 190), fill="red")
        draw.rectangle((260, 60, 400, 190), fill="blue")
        output = BytesIO()
        image.save(output, "PNG")
        png = output.getvalue()
        source_blocks = [] if args.via_upload_api else [
            upload("验收资料.txt", text, "text/plain"), upload("参考图.png", png, "image/png")]
        if source_blocks:
            record(stage, files=[dict(file_name=b["file_name"], size_bytes=b["size_bytes"]) for b in source_blocks])

        with TestClient(create_app(), raise_server_exceptions=False) as client:
            try:
                stage = "authenticated_api"
                password = secrets.token_urlsafe(24)
                account = business_store.create_account(dict(username="attachment_check_" + test_id[:12],
                    password=password, access_level=1, is_admin=False, is_active=True))
                user_id = account["user_id"]
                login = client.post("/_ui/v1/auth/login", json=dict(username=account["username"], password=password))
                require(login.status_code == 200, "Diagnostic login failed")
                record(stage, user_id=user_id)

                if args.via_upload_api:
                    stage = "frontend_multipart_upload"
                    source_blocks = [upload("验收资料.txt", text, "text/plain", client),
                                     upload("参考图.png", png, "image/png", client)]
                    record(stage, files=[dict(file_name=b["file_name"], size_bytes=b["size_bytes"]) for b in source_blocks])

                stage = "first_message_json"
                response = client.post("/_ui/v1/runs", json=dict(stream=False, agent_role="general_assistant",
                    content=[dict(type="text", text="请实际读取上传的文本附件，报告项目名称、预算、验收码；"
                        "同时看上传图片，描述左右两侧各是什么颜色和形状。简短回答即可。不要分派子任务。"), *source_blocks]))
                require(response.status_code == 200, f"Run HTTP status {response.status_code}")
                result = response.json()
                thread_id = result.get("thread_id")
                report.update(user_id=user_id, thread_id=thread_id)
                require(result["status"] == "completed", "Run failed: " + json.dumps(result.get("error"), ensure_ascii=False))
                answer = result["message"]
                require(code in answer and "32000" in answer.replace(",", ""), "Model did not read text fixture")
                require("红" in answer and "蓝" in answer and "圆" in answer
                        and any(word in answer for word in ("矩形", "方形", "方块")), "Model did not identify image fixture")
                record(stage, thread_id=thread_id, run_id=result["run_id"], message=answer)

                stage = "owned_storage_and_history"
                imported = imported_from_history(client)
                require(len(imported) == 2, "Imported attachments missing from history")
                for block, original in zip(imported, (text, png)):
                    require(block["object_key"].startswith(f"data/{thread_id}/uploads/"), "Wrong target session prefix")
                    raw = own_client.get_object(Bucket=destination_bucket, Key=block["object_key"])["Body"]
                    try:
                        copied = raw.get_raw_stream().read()
                    finally:
                        raw.get_raw_stream().close()
                    require(hashlib.sha256(copied).hexdigest() == hashlib.sha256(original).hexdigest(), "Cross-bucket hash mismatch")
                    require(delivered_content(client, block["url"]) == original, "Authenticated attachment delivery mismatch")
                report["attachments"] = imported
                record(stage, attachments=[{k: block[k] for k in ("file_name", "path", "object_key", "sha256")} for block in imported])

                stage = "existing_session_sse"
                followup = upload("补充资料.txt", f"本轮新增验收码：{next_code}\n".encode(), "text/plain", client)
                response = client.post("/_ui/v1/runs", json=dict(thread_id=thread_id, stream=True, content=[
                    dict(type="text", text="读取本轮新上传的补充资料，告诉我新增验收码。"), followup]))
                require(response.status_code == 202, "Background submission failed")
                response = client.get(f"/_ui/v1/runs/{response.json()['run_id']}/events")
                require(response.status_code == 200, "SSE HTTP request failed")
                events = []
                for raw in response.text.replace("\r\n", "\n").split("\n\n"):
                    lines = raw.splitlines()
                    event = next((line[7:] for line in lines if line.startswith("event: ")), None)
                    data = next((line[6:] for line in lines if line.startswith("data: ")), None)
                    if event and data:
                        payload = json.loads(data)
                        if event == "run.snapshot":
                            event = "run.completed" if payload["status"] == "completed" else "run.failed"
                        events.append((event, payload))
                require(events and events[-1][0] == "run.completed", "Streaming run did not complete: "
                        + json.dumps(events[-1] if events else None, ensure_ascii=False))
                require(any(name == "attachments.imported" for name, _ in events), "Missing attachment import event")
                require(next_code in events[-1][1]["message"], "Model did not read follow-up attachment")
                record(stage, events=[name for name, _ in events], message=events[-1][1]["message"])

                if args.cleanup_source:
                    stage = "source_independence"
                    for key in source_keys:
                        source_client.delete_object(Bucket=frontend.cos_bucket, Key=key)
                    source_keys.clear()
                    for block in imported:
                        require(bool(delivered_content(client, block["url"])),
                                "Owned copy depends on source object")
                    record(stage, source_fixtures_deleted=True)

                stage = "sandbox_recreation"
                retire()
                response = client.post("/_ui/v1/runs", json=dict(thread_id=thread_id, stream=False, content=[dict(
                    type="text", text="请重新从沙箱文件读取最初上传的验收资料.txt，告诉我其中的验收码。"
                    "必须用文件工具或 execute 重新读取，不要只引用对话记忆。")]))
                result = response.json()
                require(response.status_code == 200 and result.get("status") == "completed"
                        and code in result.get("message", ""), "Recreated sandbox cannot read persisted attachment")
                with business_store.connection() as conn:
                    rows = conn.execute("SELECT content FROM agent_messages WHERE run_id=%s AND role='tool_call'",
                                        (result["run_id"],)).fetchall()
                require(any(call.get("tool_name") in {"read_file", "execute"} for row in rows for call in row["content"]),
                        "Recreation check must actually read the file")
                record(stage, message=result["message"])
            finally:
                retire()
                record("sandbox_cleanup")
                if user_id:
                    client.post("/_ui/v1/auth/logout")
                    # Preserve reviewable conversation evidence without leaving
                    # an enabled diagnostic login in the account list.
                    with business_store.connection() as conn:
                        conn.execute("UPDATE app_users SET is_active=false WHERE user_id=%s", (user_id,))
                        conn.commit()
    except Exception as exc:
        # Never emit raw SDK errors, which can contain signatures and credentials.
        item = dict(check=stage, status="failed", error_type=type(exc).__name__)
        if isinstance(exc, RuntimeError):
            item["message"] = str(exc)[:1500]
        checks.append(item)
        print(json.dumps(item, ensure_ascii=False), flush=True)
    finally:
        if args.cleanup_source and source_keys:
            try:
                for key in source_keys:
                    source_client.delete_object(Bucket=frontend.cos_bucket, Key=key)
                record("source_fixture_cleanup", deleted=len(source_keys))
            except Exception:
                checks.append(dict(check="source_fixture_cleanup", status="failed"))
        report["passed"] = bool(checks) and all(item["status"] == "passed" for item in checks)
        report["finished_at"] = datetime.now(timezone.utc).isoformat()
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
        print(json.dumps(dict(passed=report["passed"], report=str(args.report))), flush=True)
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
