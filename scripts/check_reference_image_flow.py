"""Verify upload -> private sandbox reference -> agent image edit -> COS delivery.

Creates only a diagnostic user/session and retires its own sandbox afterwards.
The source upload is removed; the owned reference and generated image remain
available for inspecting the result. Credentials/signatures are never reported.
"""

import argparse
from datetime import datetime, timezone
import hashlib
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
    from PIL import Image
    from app.config import get_settings
    from app.business_store import business_store
    from app.main import create_app
    from app.object_storage import cos_client
    from app.runtime import runtime
    from app.sandbox.store import SandboxStore

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reference", type=Path, required=True)
    parser.add_argument("--prompt", required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    args.output_dir.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(level=logging.WARNING)
    for logger in ("httpx", "httpcore", "qcloud_cos", "e2b"):
        logging.getLogger(logger).setLevel(logging.WARNING)
    settings = get_settings()
    settings.subagents_enabled = False
    settings.sandbox_ttl_seconds = 300
    settings.attachment_source_hosts = (f"{settings.cos_bucket}.cos.{settings.cos_region}.myqcloud.com",)
    report = dict(started_at=datetime.now(timezone.utc).isoformat(), checks=[])
    stage = "configuration"
    user_id = thread_id = source_key = None

    def require(condition, message):
        if not condition:
            raise RuntimeError(message)

    def record(name, **details):
        item = dict(check=name, status="passed", **details)
        report["checks"].append(item)
        print(json.dumps(item, ensure_ascii=False), flush=True)

    try:
        reference = args.reference.read_bytes()
        with Image.open(args.reference) as image:
            mime = Image.MIME[image.format]
        local_reference = args.output_dir / args.reference.name
        local_reference.write_bytes(reference)
        record(stage, reference_sha256=hashlib.sha256(reference).hexdigest())
        with TestClient(create_app(), raise_server_exceptions=False) as client:
            try:
                stage = "upload_reference"
                password = secrets.token_urlsafe(24)
                account = business_store.create_account(dict(username="reference_check_" + uuid4().hex[:12],
                    password=password, access_level=1, is_admin=False, is_active=True))
                user_id = account["user_id"]
                require(client.post("/_ui/v1/auth/login", json=dict(username=account["username"], password=password)).status_code == 200,
                        "Diagnostic login failed")
                response = client.post("/_ui/v1/attachments", files={"file": (args.reference.name, reference, mime)})
                require(response.status_code == 201, f"Upload HTTP status {response.status_code}")
                block = response.json()
                source_key = unquote(urlsplit(block["url"]).path).lstrip("/")
                record(stage, file_name=block["file_name"], size_bytes=block["size_bytes"])

                stage = "agent_reference_edit"
                response = client.post("/_ui/v1/runs", json=dict(agent_role="general_assistant", stream=False,
                    content=[dict(type="text", text=args.prompt), block]))
                result = response.json()
                thread_id = result.get("thread_id")
                report["thread_id"] = thread_id
                require(response.status_code == 200 and result.get("status") == "completed",
                        "Agent run failed: " + json.dumps(result.get("error"), ensure_ascii=False))
                artifacts = [item for item in result.get("artifacts", []) if item.get("type") == "image"]
                require(bool(artifacts), "Agent did not deliver an image")
                with business_store.connection() as conn:
                    rows = conn.execute("SELECT content FROM agent_messages WHERE run_id=%s AND role='tool_call'",
                                        (result["run_id"],)).fetchall()
                calls = [call for row in rows for call in row["content"] if call.get("tool_name") == "generate_image"]
                require(bool(calls), "Agent did not invoke generate_image")
                arguments = calls[-1]["arguments"]
                if isinstance(arguments, str):
                    arguments = json.loads(arguments)
                paths = arguments.get("reference_images", [])
                require(len(paths) == 1 and paths[0].startswith("/workspace/uploads/"),
                        "Agent did not pass the uploaded private reference path")
                record(stage, run_id=result["run_id"], reference_paths=paths, message=result["message"])

                stage = "download_edited_image"
                item = artifacts[0].get("metadata") or artifacts[0]
                require(item.get("path", "").startswith("/workspace/generated/images/"), "Image is not in workspace")
                listing = client.get(f"/_ui/v1/threads/{thread_id}/files", params={"path": str(Path(item["path"]).parent)})
                require(listing.status_code == 200 and any(entry["path"] == item["path"]
                        for entry in listing.json()["entries"]), "Image is missing from workspace file list")
                redirect = client.get(item["url"], follow_redirects=False)
                require(redirect.status_code == 307, "Authenticated image download failed")
                with httpx.Client(timeout=60, trust_env=False, follow_redirects=False) as download:
                    response = download.get(redirect.headers["location"])
                    require(response.status_code == 200, "Edited image download failed")
                    data = response.content
                path = args.output_dir / "edited.png"
                path.write_bytes(data)
                with Image.open(path) as image:
                    image.load()
                    size = list(image.size)
                require(hashlib.sha256(data).digest() != hashlib.sha256(reference).digest(), "Model returned the unedited reference")
                report.update(reference_file=str(local_reference), edited_file=str(path), output_url=item["url"])
                record(stage, output_file=str(path), size=size, size_bytes=len(data))
            finally:
                if source_key:
                    cos_client(settings).delete_object(Bucket=settings.cos_bucket, Key=source_key)
                    record("source_cleanup")
                if user_id and thread_id:
                    store = SandboxStore()
                    row = store.get(user_id, thread_id)
                    if row and row["sandbox_id"] and row["status"] != "absent":
                        runtime.get_sandbox_manager().provider.kill(row["sandbox_id"])
                        store.state(dict(user_id=user_id, thread_id=thread_id), row["sandbox_id"], "absent")
                    record("sandbox_cleanup")
                if user_id:
                    client.post("/_ui/v1/auth/logout")
                    with business_store.connection() as conn:
                        conn.execute("UPDATE app_users SET is_active=false WHERE user_id=%s", (user_id,))
                        conn.commit()
    except Exception as exc:
        item = dict(check=stage, status="failed", error_type=type(exc).__name__)
        if isinstance(exc, RuntimeError):
            item["message"] = str(exc)[:1500]
        report["checks"].append(item)
        print(json.dumps(item, ensure_ascii=False), flush=True)
    finally:
        report["passed"] = bool(report["checks"]) and all(item["status"] == "passed" for item in report["checks"])
        report["finished_at"] = datetime.now(timezone.utc).isoformat()
        target = args.output_dir / "report.json"
        target.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
        print(json.dumps(dict(passed=report["passed"], report=str(target))), flush=True)
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
