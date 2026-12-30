"""Validate saved sections independently and render a fresh delivery bundle."""
import argparse
import json
import re
from pathlib import Path
from uuid import uuid4

from pydantic import TypeAdapter, ValidationError

from report_schema import Appendix, Companion, Overview, TVReport


def sections():
    for key, field in TVReport.model_fields.items():
        if key not in {"overview_report", "appendix_tables", "companion_md"}:
            yield f"{key}.json", None, key, field.rebuild_annotation()
    for key, field in Overview.model_fields.items():
        yield f"{key}.json", "overview_report", key, field.rebuild_annotation()
    for key in ("ip", "story", "char", "struct"):
        yield f"appendix_{key}.json", "appendix_tables", key, Appendix
    for key in Companion.model_fields:
        yield f"{key.removesuffix('_md')}.md", "companion_md", key, str


def assemble(parts, check_only=False):
    data = {}
    missing = []
    errors = []
    for filename, parent, key, schema in sections():
        path = parts / filename
        if not path.is_file():
            missing.append(filename)
            continue
        try:
            text = path.read_text(encoding="utf-8-sig")
            if not text.strip():
                raise ValueError("文件为空")
            value = text if path.suffix == ".md" else TypeAdapter(schema).validate_json(text)
        except ValidationError as exc:
            for error in exc.errors(include_input=False)[:5]:
                location = ".".join(map(str, error["loc"]))
                errors.append(f"{filename} {location}: {error['msg']}")
            continue
        except ValueError as exc:
            errors.append(f"{filename}: {exc}")
            continue
        target = data.setdefault(parent, {}) if parent else data
        target[key] = value
    if errors:
        raise SystemExit("\n".join(errors))
    if check_only:
        print(json.dumps({"missing": missing, "status": "incomplete" if missing else "checked"}))
        return
    if missing:
        raise SystemExit("缺少文件 " + ", ".join(missing))
    return TVReport.model_validate(data)


def build(directory):
    from render_report import main as render

    report = assemble(directory / "parts")
    title = re.sub(r'[\x00-\x1f<>:"/\\|?*]', '_', report.meta.title).strip(' .')
    title = title.encode()[:160].decode('utf-8', 'ignore').rstrip() or '未命名'
    output = directory / f"report-{uuid4().hex}"
    output.mkdir()
    source = output / "report.json"
    source.write_text(report.model_dump_json(exclude_none=True), encoding="utf-8")
    render(source, output / f"{title}－电视剧项目评估报告")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path)
    parser.add_argument("--check", action="store_true", help="只检查已有分段并列出缺失文件")
    args = parser.parse_args()
    if args.check:
        assemble(args.directory / "parts", check_only=True)
    else:
        build(args.directory)
