"""Live Word/PDF upload -> forced sandbox text extraction -> model diagnostic.

Uses one generated page, a disposable PostgreSQL schema and a fresh sandbox.
Exercises JSON and SSE with the same PDF to verify cache reuse. Real cloud
model, AGS and storage usage may incur charges. Reports contain no credentials,
signed URLs or authentication tokens. Existing application data is untouched.
"""

import argparse
from datetime import datetime, timezone
import hashlib
import json
import logging
import os
from io import BytesIO
from pathlib import Path
import secrets
import sys
from urllib.parse import unquote, urlsplit
from uuid import uuid4
from xml.sax.saxutils import escape
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def make_pdf(code):
    """Create a one-page PDF with searchable text and no third-party dependency."""
    lines = ["PDF PARSING CHECK", "Project: Harbor Music Festival",
             f"Verification code: {code}", "Budget: 32000 CNY"]
    drawing = "BT /F1 18 Tf 50 780 Td " + " 0 -40 Td ".join(f"({line}) Tj" for line in lines) + " ET"
    stream = drawing.encode("ascii")
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream"]
    result = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = [0]
    for index, obj in enumerate(objects, 1):
        offsets.append(len(result))
        result.extend(f"{index} 0 obj\n".encode() + obj + b"\nendobj\n")
    xref = len(result)
    result.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode())
    for offset in offsets[1:]:
        result.extend(f"{offset:010d} 00000 n \n".encode())
    result.extend(f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    return bytes(result)


def make_docx(code):
    """Create a minimal Word document with paragraphs and a real table."""
    document = ('<?xml version="1.0" encoding="UTF-8"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>'
        '<w:p><w:r><w:t>WORD PARSING CHECK</w:t></w:r></w:p>'
        '<w:p><w:r><w:t>Verification code: ' + escape(code) + '</w:t></w:r></w:p>'
        '<w:tbl><w:tr><w:tc><w:p><w:r><w:t>Budget</w:t></w:r></w:p></w:tc>'
        '<w:tc><w:p><w:r><w:t>32000 CNY</w:t></w:r></w:p></w:tc></w:tr></w:tbl>'
        '<w:sectPr/></w:body></w:document>')
    output = BytesIO()
    with ZipFile(output, "w") as archive:
        archive.writestr('[Content_Types].xml',
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/word/document.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>')
        archive.writestr('_rels/.rels',
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
            'Target="word/document.xml"/></Relationships>')
        archive.writestr('word/document.xml', document)
    return output.getvalue()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--format", choices=("pdf", "docx"), default="pdf")
    args = parser.parse_args()
    logging.basicConfig(level=logging.ERROR)
    for name in ("httpx", "httpcore", "qcloud_cos", "e2b", "openai"):
        logging.getLogger(name).setLevel(logging.ERROR)

    from fastapi.testclient import TestClient
    import psycopg
    from psycopg import sql
    from app.business_store import business_store
    from app.config import get_settings
    from app.document_parsing import _read_object, parsing_enabled
    from app.errors import AppError, ErrorCode
    from app.main import create_app
    from app.object_storage import cos_client
    from app.runtime import runtime
    from app.sandbox.delivery import mounted_object_key, mounted_storage
    from app.sandbox.store import SandboxStore

    settings = get_settings()
    settings.subagents_enabled = False
    settings.sandbox_ttl_seconds = 300
    test_id = uuid4().hex
    schema = "pdf_check_" + test_id
    code = "PDFCHECK" + "".join(secrets.choice("ABCDEFGHJKMNPQRSTUVWXYZ") for _ in range(12))
    checks = []
    report = dict(test_id=test_id, format=args.format, started_at=datetime.now(timezone.utc).isoformat(), checks=checks)
    stage, user_id, thread_id = "configuration", None, None
    source_key, admin, created_schema = None, None, False
    original_options = os.environ.get("PGOPTIONS")

    def write_report():
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")

    def record(name, **details):
        item = dict(check=name, status="passed", **details)
        checks.append(item)
        write_report()
        print(json.dumps(item, ensure_ascii=False), flush=True)

    def require(condition, message):
        if not condition:
            raise RuntimeError(message)

    def history_pdf(client):
        response = client.get(f"/_ui/v1/threads/{thread_id}/messages")
        require(response.status_code == 200, "Cannot read persisted PDF metadata")
        history = response.json()
        require("q-signature" not in json.dumps(history), "Signed URL leaked into history")
        return next(block for message in history["messages"]
            for block in (message.get("user") or {}).get("content", [])
            if block.get("parsed_document", {}).get("status") == "ready")

    def saved_cache(own_client, bucket, block):
        owner = hashlib.sha256((user_id + ":" + thread_id).encode()).hexdigest()
        parsed = block["parsed_document"]
        prefix = "pdf-text-cache" if parsed.get("format", "pdf") == "pdf" else "document-text-cache"
        key = f"{prefix}/{owner}/{block['sha256']}/{parsed['parser']}.json"
        return json.loads(_read_object(own_client, bucket, key, 2 * 1024 * 1024))

    def check_answer(run_id, answer):
        compact = "".join(char for char in answer.upper() if char.isalnum())
        require(code in compact and "32000" in compact, "Model did not read the PDF verification code and budget")
        with business_store.connection() as conn:
            rows = conn.execute("SELECT content FROM agent_messages WHERE run_id=%s AND role='tool_call'", (run_id,)).fetchall()
        calls = [call for row in rows for call in row["content"]]
        require(any(call.get("tool_name") in {"read_file", "execute", "grep"}
                    and any(root in json.dumps(call, ensure_ascii=False) for root in ("/workspace/inputs/", "/workspace/parsed/")) for call in calls),
                "Model must actually read the parsed files")
        require(not any("/workspace/uploads/" in json.dumps(call, ensure_ascii=False) for call in calls),
                "Model attempted to read the original PDF")

    try:
        require(parsing_enabled(settings) and settings.sandbox_enabled and settings.agent_backend == "deepagents",
                "Document parsing and the DeepAgents sandbox must be enabled")
        bucket, region = mounted_storage(settings)
        own_client = cos_client(settings, region=region)
        upload_client = cos_client(settings)
        record(stage)

        stage = "isolated_database"
        admin = psycopg.connect(business_store.database_uri(), autocommit=True, connect_timeout=5)
        admin.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        created_schema = True
        os.environ["PGOPTIONS"] = f"{original_options or ''} -csearch_path={schema}".strip()

        with TestClient(create_app(), raise_server_exceptions=False) as client:
            try:
                with business_store.connection() as conn:
                    require(conn.execute("SHOW search_path").fetchone()["search_path"] == schema,
                            "Diagnostic database isolation failed")
                record(stage)

                stage = "authenticated_upload"
                password = secrets.token_urlsafe(24)
                account = business_store.create_account(dict(username="pdf_check_" + test_id[:12],
                    password=password, access_level=1, is_admin=False, is_active=True))
                user_id = account["user_id"]
                login = client.post("/_ui/v1/auth/login", json=dict(username=account["username"], password=password))
                require(login.status_code == 200, "Diagnostic login failed")
                document = make_pdf(code) if args.format == "pdf" else make_docx(code)
                mime = "application/pdf" if args.format == "pdf" else "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
                uploaded = client.post("/_ui/v1/attachments", files={"file": ("文档验收." + args.format, document, mime)})
                require(uploaded.status_code == 201, f"PDF upload HTTP {uploaded.status_code}")
                source = uploaded.json()
                source_key = unquote(urlsplit(source["url"]).path).lstrip("/")
                record(stage, file_bytes=len(document))

                stage = "json_pdf_run"
                prompt = "请实际读取上传文档的解析正文，只报告 Verification code 和 Budget；不要分派子任务。"
                response = client.post("/_ui/v1/runs", json=dict(stream=False, agent_role="general_assistant",
                    content=[dict(type="text", text=prompt), source]))
                require(response.status_code == 200, f"PDF Run HTTP {response.status_code}")
                result = response.json()
                thread_id = result.get("thread_id")
                report["thread_id"] = thread_id
                if result.get("status") != "completed":
                    error = result.get("error") or {}
                    raise AppError(ErrorCode.DOCUMENT_PARSE_FAILED, error.get("message", "PDF run failed"))
                check_answer(result["run_id"], result["message"])
                record(stage, run_id=result["run_id"], answer=result["message"])

                stage = "parsed_storage"
                block = history_pdf(client)
                parsed = block["parsed_document"]
                row = SandboxStore().get(user_id, thread_id)
                text = "\n".join(_read_object(own_client, bucket,
                    mounted_object_key(settings, row["storage_key"], path), 4 * 1024 * 1024).decode("utf-8-sig")
                    for path in parsed["markdown_paths"])
                require(code in text and "32000" in text, "Stored Markdown did not contain PDF text")
                initial_cache = saved_cache(own_client, bucket, block)
                require(initial_cache["status"] == "ready", "Missing durable text extraction cache")
                record(stage, success_pages=parsed.get("success_pages"), failed_page_count=parsed.get("failed_page_count"),
                       line_count=parsed.get("line_count"), format=parsed.get("format"),
                       markdown_paths=parsed["markdown_paths"], json_files=len(parsed["json_paths"]))

                stage = "sse_cache_reuse"
                response = client.post("/_ui/v1/runs", json=dict(stream=True, thread_id=thread_id,
                    content=[dict(type="text", text=prompt + "本轮必须重新使用工具读取。"), source]))
                require(response.status_code == 202, "SSE submission failed")
                run_id = response.json()["run_id"]
                output = client.get(f"/_ui/v1/runs/{run_id}/events")
                require(output.status_code == 200, "SSE subscription failed")
                names = [line[7:] for line in output.text.splitlines() if line.startswith("event: ")]
                require("attachments.parsing" in names and "attachments.parsed" in names, "Missing PDF progress events")
                result = client.get(f"/_ui/v1/runs/{run_id}").json()
                require(result.get("status") == "completed", "Cached PDF run failed")
                check_answer(run_id, result["message"])
                require(saved_cache(own_client, bucket, block) == initial_cache,
                        "Identical PDF did not reuse its text extraction cache")
                record(stage, run_id=run_id, events=names, answer=result["message"], same_cache=True)
            finally:
                if user_id and thread_id:
                    row = SandboxStore().get(user_id, thread_id)
                    if row and row.get("sandbox_id") and row["status"] != "absent":
                        runtime.get_sandbox_manager().provider.kill(row["sandbox_id"])
                        record("sandbox_cleanup", sandbox_id=row["sandbox_id"])
    except Exception as exc:
        item = dict(check=stage, status="failed", error_type=type(exc).__name__)
        if isinstance(exc, (AppError, RuntimeError)):
            item["message"] = str(exc)[:1200]
        checks.append(item)
        print(json.dumps(item, ensure_ascii=False), flush=True)
    finally:
        if source_key:
            try:
                upload_client.delete_object(Bucket=settings.cos_bucket, Key=source_key)
                record("upload_fixture_cleanup")
            except Exception:
                checks.append(dict(check="upload_fixture_cleanup", status="failed"))
        if created_schema:
            try:
                admin.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))
                record("database_cleanup")
            except Exception:
                checks.append(dict(check="database_cleanup", status="failed"))
        if admin:
            admin.close()
        if original_options is None:
            os.environ.pop("PGOPTIONS", None)
        else:
            os.environ["PGOPTIONS"] = original_options
        report.update(passed=bool(checks) and all(check["status"] == "passed" for check in checks),
                      finished_at=datetime.now(timezone.utc).isoformat())
        write_report()
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
