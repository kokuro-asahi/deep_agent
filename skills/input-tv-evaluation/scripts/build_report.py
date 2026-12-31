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


STAGES = {
    "collection": "basic_info character_map character_relations scene_dissection",
    "craft": "perspectives story_review char_review benchmarks_10 struct_pros struct_cons episodes",
    "market": "comps market_temp policy_window swot compliance sources",
    "score": "appendix_ip appendix_story appendix_char appendix_struct",
    "decision": "revisions next_steps meta verdict",
}


def describe(selection):
    names = STAGES.get(selection, selection).split()
    fields = {}
    for filename, _, _, schema in sections():
        if filename in names or Path(filename).stem in names:
            fields[filename] = ("Markdown 正文" if filename.endswith(".md")
                                else TypeAdapter(schema).json_schema())
    if not fields:
        raise SystemExit("未知分段，请指定文件名或 " + ", ".join(STAGES))
    return fields


def assemble(parts, check_only=False):
    data = {}
    checked = []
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
        checked.append(filename)
        target = data.setdefault(parent, {}) if parent else data
        target[key] = value
    if errors:
        raise SystemExit("\n".join(errors))
    if check_only:
        print(json.dumps({"checked": checked, "missing": missing, "status": "incomplete" if missing else "checked"}))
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
    parser.add_argument("directory", type=Path, nargs="?")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--schema", help="按阶段或分段名查询字段")
    mode.add_argument("--check", action="store_true", help="只检查已有分段并列出缺失文件")
    args = parser.parse_args()
    if args.schema:
        print(json.dumps(describe(args.schema), ensure_ascii=False, separators=(",", ":")))
    elif args.directory is None:
        parser.error("请提供任务目录")
    elif args.check:
        assemble(args.directory / "parts", check_only=True)
    else:
        build(args.directory)
