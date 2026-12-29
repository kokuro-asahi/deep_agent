"""Serialize validated skill data and invoke its existing sandbox renderer."""

import json
import re
import shlex
from uuid import uuid4

from app.sandbox.backend import execution_scope
from app.sandbox.skill_packages import plan_upload, selected_sources


def render_structured_file(skill_id, directory, payload, *, report_name=None, bundle=False,
                           renderer="render_report.py", arguments=("{input}", "{output}")):
    from app.runtime import runtime

    scope = execution_scope()
    manager = runtime.get_sandbox_manager()
    if manager is None:
        return {"status": "failed", "error": "生成文件需要开启沙箱（SANDBOX_ENABLED=true）"}
    # Standalone adapter calls without a RunGuard plan still support one package.
    def standalone_files():
        yield from plan_upload(manager.settings, selected_sources(manager.settings, (skill_id,)))

    content = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
    stem = f"{directory}/report-{uuid4().hex}"
    # Isolate each submission while keeping the published basename stable.
    if report_name:
        title, label = report_name
        title = re.sub(r'[\x00-\x1f<>:"/\\|?*]', '_', title).strip(' .')
        title = title.encode('utf-8')[:160].decode('utf-8', 'ignore').rstrip() or '未命名'
        directory = stem
        stem = f"{directory}/{title}－{label}"
    source, output = stem + ".json", stem + ".pdf"
    manifest = stem + "/manifest.json" if bundle else stem + ".manifest.json"
    script = f"/skills/{skill_id}/scripts/{renderer}"
    values = {"input": source, "output": output, "stem": stem}
    args = [argument.format_map(values) for argument in arguments]
    prepare = ("from pathlib import Path\n"
               f"directory = Path({directory!r})\n"
               "if not directory.resolve().is_relative_to('/workspace'):\n"
               "    raise ValueError('输出目录必须位于 /workspace 内')\n"
               "directory.mkdir(parents=True, exist_ok=True)\n")
    with manager.operation(scope, standalone_files()) as sandbox:
        result = manager.provider.run(sandbox, "python3 -c " + shlex.quote(prepare), timeout=20)
        if result.exit_code:
            return {"status": "failed", "error": "文件输出目录不可用，请检查 " + directory}
        # Keep long report bodies out of shell arguments and let json.dumps
        # handle all quotes, newlines, commas and brackets deterministically.
        sandbox.files.write(source, content, user=manager.settings.sandbox_user, request_timeout=30)
        result = manager.provider.run(sandbox, shlex.join(["python3", "-X", "utf8", script, *args]),
                                      timeout=manager.settings.sandbox_command_timeout_seconds)
    try:
        summary = json.loads(result.stdout)
    except (ValueError, TypeError):
        summary = None
    if result.exit_code or not isinstance(summary, dict) or summary.get("status") != "succeeded":
        detail = summary.get("error") if isinstance(summary, dict) else None
        return {"status": "failed", "input_path": source,
                "error": "数据已保存，文件渲染失败：" + str(detail or result.stderr or result.stdout)[-2000:]}
    files = summary.get("files")
    valid = summary.get("manifest_path") == manifest and isinstance(files, list) and bool(files)
    if bundle:
        valid = valid and all(isinstance(file, dict) and isinstance(file.get("path"), str)
                              and file["path"].startswith(stem + "/") for file in files)
    else:
        valid = (valid and summary.get("path") == output and type(summary.get("pages")) is int
                 and summary["pages"] > 0 and files == [{"path": output}])
    if not valid:
        return {"status": "failed", "input_path": source, "error": "渲染器未返回有效的文件结果，请检查沙箱日志"}
    return {**summary, "input_path": source}
