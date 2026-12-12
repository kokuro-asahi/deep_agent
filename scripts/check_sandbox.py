"""Check the configured AGS tool using fresh test threads, without the app DB.

Creates up to three short-lived instances and retires only those instances.
Leaves a small check file in the test thread's COS directory as evidence.
"""

import argparse
import copy
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import shlex
import sys
from uuid import uuid4


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.config import get_settings
from app.sandbox.provider import TencentProvider


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, help="Optional local JSON report (no API key).")
    parser.add_argument("--cleanup-sandbox", help="Only retire the given diagnostic instance; do not create one.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--ppt", action="store_true", help="Validate the standalone PPT skill in one fresh sandbox.")
    mode.add_argument("--script-eval", action="store_true", help="Validate script evaluation PDF rendering in one fresh sandbox.")
    mode.add_argument("--story-scoring", action="store_true", help="Validate story scoring PDF rendering in one fresh sandbox.")
    mode.add_argument("--input-lab", action="store_true", help="Validate audit, Nicholl, novel Word and screenwriting files in one fresh sandbox.")
    parser.add_argument("--pip-index-url", "--ppt-index-url", dest="pip_index_url",
                        help="Optional public pip index for the diagnostic sandbox only.")
    args = parser.parse_args()
    settings = copy.copy(get_settings())
    # Keep the validation cost bounded independently of the production TTL.
    settings.sandbox_ttl_seconds = 600 if args.input_lab else 300 if args.ppt or args.script_eval or args.story_scoring else 120
    provider = TencentProvider(settings)
    thread_id = f"thread_{uuid4().hex}"
    other_thread_id = f"thread_{uuid4().hex}"
    checks, live = [], {}
    report = dict(started_at=datetime.now(timezone.utc).isoformat(),
                  template=settings.sandbox_template, domain=settings.sandbox_domain,
                  mount=settings.sandbox_cos_mount, thread_id=thread_id,
                  other_thread_id=other_thread_id, test_ttl_seconds=settings.sandbox_ttl_seconds, checks=checks)
    stage = "configuration"

    def record(name, **detail):
        checks.append(dict(check=name, status="passed", **detail))
        print(json.dumps(checks[-1], ensure_ascii=False), flush=True)

    def run(handle, command, *, timeout=20):
        result = provider.run(handle, command, timeout=timeout)
        if result.exit_code:
            raise RuntimeError(f"Command exited {result.exit_code}: {result.stderr[:500]}")
        return result.stdout.strip()

    def create(key):
        handle = provider.create(key)
        live[handle.sandbox_id] = handle
        return handle

    def retire(handle):
        provider.kill(handle.sandbox_id)
        live.pop(handle.sandbox_id, None)

    def safe_error(exc):
        message = str(exc)
        if settings.sandbox_api_key:
            message = message.replace(settings.sandbox_api_key, "[REDACTED]")
        message = re.sub(r"(https?://[^\s?]+)\?[^\s]+", r"\1?[REDACTED]", message)
        return dict(error_type=type(exc).__name__, message=message[:1500])

    skills = (("/skills/sandbox-check/scripts/check.py", b"print('SKILL_OK')\n"),)
    if args.input_lab:
        from app.sandbox.backend import selected_skills_backend
        _, skills = selected_skills_backend(settings, (
            "input-lab-audit", "input-lab-nicholl",
            "input-lab-novel-adaptation", "input-lab-screenwriting"))
    if args.ppt or args.script_eval or args.story_scoring:
        from app.sandbox.backend import selected_skills_backend
        skill_id = ("ppt-generation" if args.ppt else
                    "input-lab-story-scoring" if args.story_scoring else "input-script-evaluation")
        _, skills = selected_skills_backend(settings, (skill_id,))
    if args.cleanup_sandbox:
        try:
            provider.kill(args.cleanup_sandbox)
            print(json.dumps(dict(cleanup_complete=True, sandbox_id=args.cleanup_sandbox)), flush=True)
            return 0
        except Exception as exc:
            print(json.dumps(dict(cleanup_complete=False, **safe_error(exc)), ensure_ascii=False), flush=True)
            return 1
    try:
        provider.validate()
        record(stage)
        stage = "create"
        first = create(thread_id)
        record(stage, sandbox_id=first.sandbox_id)

        stage = "mount_and_shell"
        provider.initialize(first, skills)
        assert run(first, "printf SHELL_OK") == "SHELL_OK", "Unexpected shell output"
        record(stage, working_directory=run(first, "pwd"))

        if args.input_lab:
            from app.sandbox.artifacts import SandboxManifest

            def check_delivery(summary, count):
                assert summary["status"] == "succeeded"
                manifest = SandboxManifest.model_validate_json(first.files.read(
                    summary["manifest_path"], user=settings.sandbox_user))
                assert len(manifest.files) == count
                assert summary["files"] == [dict(path=item.path) for item in manifest.files]
                for item in manifest.files:
                    assert item.path.startswith("/workspace/")
                    content = first.files.read(item.path, format="bytes", user=settings.sandbox_user)
                    assert content
                    if item.path.endswith(".pdf"):
                        assert content.startswith(b"%PDF-")
                    elif item.path.endswith(".docx"):
                        from io import BytesIO
                        from zipfile import ZipFile
                        with ZipFile(BytesIO(content)) as archive:
                            assert "宋体" in archive.read("word/document.xml").decode()
                return summary

            for skill_id, imports in (
                ("input-lab-audit", "reportlab, pdfrw, PIL"),
                ("input-lab-nicholl", "reportlab, pypdf, PIL"),
                ("input-lab-novel-adaptation", "docx, markdown_it"),
            ):
                stage = skill_id + "_dependencies"
                probe = provider.run(first, "python3 -c " + shlex.quote("import " + imports), timeout=15)
                if probe.exit_code:
                    index = shlex.quote(args.pip_index_url or "https://mirrors.cloud.tencent.com/pypi/simple")
                    run(first, "python3 -m pip install --user --timeout 10 --retries 1 --index-url " + index
                        + " -r /skills/" + skill_id + "/requirements.txt", timeout=120)
                record(stage)

            stage = "audit_render"
            audit = check_delivery(json.loads(run(first,
                "python3 /skills/input-lab-audit/scripts/render_report.py "
                "/skills/input-lab-audit/examples/report-data.json /workspace/input-lab/audit.pdf",
                timeout=120)), 1)
            assert audit["coverage"] == "full" and audit["total_score"] == "1.9"
            record(stage, pages=audit["pages"], manifest_path=audit["manifest_path"])

            stage = "nicholl_render"
            first.files.write("/workspace/input-lab/nicholl.md",
                (ROOT / "skills/input-lab-nicholl/examples/example-report.md").read_text(), user=settings.sandbox_user)
            nicholl = check_delivery(json.loads(run(first,
                "python3 /skills/input-lab-nicholl/scripts/render_report.py "
                "/workspace/input-lab/nicholl.md -o /workspace/input-lab/nicholl.pdf", timeout=120)), 2)
            record(stage, pages=nicholl["pages"], manifest_path=nicholl["manifest_path"])

            stage = "novel_word_render"
            first.files.write("/workspace/input-lab/novel.md",
                (ROOT / "skills/input-lab-novel-adaptation/references/report-format.md").read_text(), user=settings.sandbox_user)
            novel = check_delivery(json.loads(run(first,
                "python3 /skills/input-lab-novel-adaptation/scripts/render_report.py "
                "/workspace/input-lab/novel.md /workspace/input-lab/novel.docx", timeout=60)), 2)
            record(stage, manifest_path=novel["manifest_path"])

            stage = "screenwriting_versions"
            first.files.write("/workspace/input-lab/setup.md",
                (ROOT / "skills/input-lab-screenwriting/examples/01-story-setup.md").read_text(), user=settings.sandbox_user)
            command = "python3 /skills/input-lab-screenwriting/scripts/project.py /workspace/input-lab/project "
            saved = check_delivery(json.loads(run(first, command + "save setup /workspace/input-lab/setup.md")), 1)
            assert saved["ref"] == "setup@v001" and saved["approved"] is False
            republished = check_delivery(json.loads(run(first, command + "publish setup@v001")), 1)
            assert republished["manifest_path"] != saved["manifest_path"]
            status = json.loads(run(first, command + "status"))
            assert status["setup"]["latest"]["ref"] == "setup@v001"
            assert status["setup"]["confirmed"] is None
            record(stage, ref=saved["ref"], manifest_path=saved["manifest_path"])

            stage = "input_lab_pdf_contents"
            program = (
                "import json; from pypdf import PdfReader; "
                "audit=PdfReader('/workspace/input-lab/audit.pdf'); "
                "nicholl=PdfReader('/workspace/input-lab/nicholl.pdf'); "
                "assert '雨夜归程' in ''.join(audit.pages[0].extract_text().split()), 'Audit cover title missing'; "
                "assert '河灯熄灭以前' in ''.join(nicholl.pages[0].extract_text().split()), 'Nicholl cover title missing'; "
                "print(json.dumps({'audit_pages':len(audit.pages),'nicholl_pages':len(nicholl.pages)}))"
            )
            details = json.loads(run(first, "python3 -c " + shlex.quote(program)))
            assert details["audit_pages"] == audit["pages"] and details["nicholl_pages"] == nicholl["pages"]
            provider.flush(first)
            record(stage, **details)

        elif args.script_eval or args.story_scoring:
            stage = "story_scoring_dependencies" if args.story_scoring else "script_eval_dependencies"
            base = "/skills/input-lab-story-scoring" if args.story_scoring else "/skills/input-script-evaluation"
            probe = provider.run(first, "python3 -c 'import reportlab, pypdf, PIL'", timeout=15)
            if probe.exit_code:
                # Match the public index used when building the AGS image.
                index_url = args.pip_index_url or "https://mirrors.cloud.tencent.com/pypi/simple"
                index = " --index-url " + shlex.quote(index_url)
                run(first, "python3 -m pip install --user --timeout 10 --retries 1" + index + " -r "
                    + base + "/requirements.txt", timeout=120)
            record(stage)
            stage = "story_scoring_render" if args.story_scoring else "script_eval_render"
            sample = "/assets/sample-report.json" if args.story_scoring else "/examples/example-report.md"
            output_path = "/workspace/story-scoring-check.pdf" if args.story_scoring else "/workspace/script-evaluation-check.pdf"
            fixture_flag = " --allow-fixture" if args.story_scoring else ""
            output = json.loads(run(first, "python3 -X utf8 " + base + "/scripts/render_report.py "
                + base + sample + (" " if args.story_scoring else " -o ") + output_path + fixture_flag, timeout=120))
            assert output["status"] == "succeeded"
            if args.story_scoring:
                assert output["total_score"] == "66.9" and output["grade"] == "基本成立"
            else:
                assert output["total_score"] == 74 and output["grade"] == "B 档"
            required_sections = (("剧本定位", "核心修改意见", "高潮与结局") if args.story_scoring
                                 else ("电影化叙事", "修改方案"))
            program = (
                "import json; from pypdf import PdfReader; "
                f"pdf=PdfReader({output_path!r}); "
                "text='\\n'.join(p.extract_text() or '' for p in pdf.pages); "
                f"assert all(section in text for section in {required_sections!r}); "
                "print(json.dumps({'pages':len(pdf.pages)}))"
            )
            details = json.loads(run(first, "python3 -c " + shlex.quote(program)))
            assert details["pages"] == output["pages"]
            from app.sandbox.artifacts import SandboxManifest
            manifest = SandboxManifest.model_validate_json(first.files.read(
                output["manifest_path"], user=settings.sandbox_user))
            assert any(item.path == output["path"] for item in manifest.files)
            content = first.files.read(output["path"], format="bytes", user=settings.sandbox_user)
            assert content[:5] == b"%PDF-"
            provider.flush(first)
            record(stage, manifest_path=output["manifest_path"], file=output["path"],
                   size_bytes=len(content), pages=output["pages"])

        elif args.ppt:
            stage = "ppt_dependencies"
            probe = provider.run(first, "python3 -c 'import pptx, pydantic, httpx'", timeout=15)
            if probe.exit_code:
                # The same isolated installation described by the Skill.
                index = " --index-url " + shlex.quote(args.pip_index_url) if args.pip_index_url else ""
                run(first, "python3 -m pip install --user --timeout 10 --retries 1" + index
                    + " -r /skills/ppt-generation/scripts/requirements.txt", timeout=120)
            record(stage)
            stage = "ppt_render"
            spec = {"title": "沙箱 PPT 验证", "slides": [
                {"layout": "cover", "title": "沙箱 PPT 验证"},
                {"title": "运行能力", "bullets": ["独立脚本运行", "文件保存到 COS"], "notes": "保留演讲者备注"},
                {"layout": "closing", "title": "谢谢"}]}
            first.files.write("/workspace/ppt-input.json", json.dumps(spec, ensure_ascii=False), user=settings.sandbox_user)
            output = json.loads(run(first, "python3 /skills/ppt-generation/scripts/render.py --input /workspace/ppt-input.json", timeout=120))
            assert output["status"] == "succeeded"
            file = output["files"][0]
            content = first.files.read(file["path"], format="bytes", user=settings.sandbox_user)
            from io import BytesIO
            from zipfile import ZipFile
            with ZipFile(BytesIO(content)) as deck:
                assert "ppt/slides/slide3.xml" in deck.namelist()
                assert "保留演讲者备注" in deck.read("ppt/notesSlides/notesSlide2.xml").decode()
            provider.flush(first)
            record(stage, manifest_path=output["manifest_path"], file=file["path"],
                   size_bytes=len(content), preview_status=file["preview_status"])
            if file["preview_status"] == "ready":
                pdf = first.files.read(file["preview_path"], format="bytes", user=settings.sandbox_user)
                assert pdf[:5] == b"%PDF-"
                record("ppt_preview", size_bytes=len(pdf))

        else:
            stage = "python_and_file_io"
            payload = dict(thread_id=thread_id, text="沙箱验证通过", squares=[n * n for n in range(6)])
            program = ("import json; from pathlib import Path; "
                       f"data={payload!r}; "
                       "Path('/workspace/sandbox-check.json').write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8'); "
                       "print(json.dumps(data, ensure_ascii=False))")
            assert json.loads(run(first, "python3 -c " + shlex.quote(program))) == payload
            first.files.write("/workspace/sandbox-check.bin", b"\x00\xff\x10", user=settings.sandbox_user)
            assert first.files.read("/workspace/sandbox-check.bin", format="bytes",
                                    user=settings.sandbox_user) == b"\x00\xff\x10"
            record(stage, file="/workspace/sandbox-check.json")

            stage = "skill_script"
            assert run(first, "python3 /skills/sandbox-check/scripts/check.py") == "SKILL_OK"
            record(stage)

            stage = "command_timeout"
            result = provider.run(first, "sleep 5", timeout=1)
            assert result.exit_code == 124, f"Expected GNU timeout exit 124, got {result.exit_code}"
            record(stage)

            stage = "renew_and_reconnect"
            before = provider.info(first.sandbox_id).end_at
            provider.renew(first.sandbox_id)
            after = provider.info(first.sandbox_id).end_at
            assert after >= before, "Renewal reduced the expiry time"
            reconnected = provider.connect(first.sandbox_id)
            assert run(reconnected, "printf RECONNECTED") == "RECONNECTED"
            record(stage, expires_at=after.isoformat())

            stage = "session_isolation"
            second = create(other_thread_id)
            provider.initialize(second, ())
            assert run(second, "test ! -e /workspace/sandbox-check.json && printf ISOLATED") == "ISOLATED", \
                "Different threads share their workspace"
            record(stage, other_sandbox_id=second.sandbox_id)
            retire(second)

            stage = "persist_and_recreate"
            provider.flush(first)
            retire(first)
            rebuilt = create(thread_id)
            provider.initialize(rebuilt, skills)
            assert rebuilt.sandbox_id != first.sandbox_id, "Instance was not replaced"
            actual = rebuilt.files.read("/workspace/sandbox-check.json", user=settings.sandbox_user)
            assert json.loads(actual) == payload, "COS contents did not survive recreation"
            record(stage, rebuilt_sandbox_id=rebuilt.sandbox_id)
    except Exception as exc:
        detail = dict(check=stage, status="failed", **safe_error(exc))
        checks.append(detail)
        print(json.dumps(detail, ensure_ascii=False), flush=True)
    finally:
        for handle in list(live.values()):
            try:
                retire(handle)
            except Exception as exc:
                detail = dict(check="cleanup", status="failed", sandbox_id=handle.sandbox_id,
                              **safe_error(exc))
                checks.append(detail)
                print(json.dumps(detail, ensure_ascii=False), flush=True)
        report["passed"] = bool(checks) and all(check["status"] == "passed" for check in checks)
        report["finished_at"] = datetime.now(timezone.utc).isoformat()
        if args.report:
            args.report.parent.mkdir(parents=True, exist_ok=True)
            args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
        print(json.dumps(dict(passed=report["passed"], thread_id=thread_id,
                              cleanup_complete=not live), ensure_ascii=False), flush=True)
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
