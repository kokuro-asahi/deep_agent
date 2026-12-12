#!/usr/bin/env python3
"""Save immutable stage drafts and report newer approved dependencies."""

import argparse
import errno
import json
import re
import tempfile
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from uuid import uuid4

STAGES = {
    "setup": ("01", "故事设置"),
    "synopsis": ("02", "故事梗概"),
    "characters": ("03", "人物小传"),
    "outline": ("04", "剧本大纲"),
    "scenes": ("05", "分场大纲"),
    "screenplay": ("06", "剧本正文"),
}
VERSION = re.compile(r"v[0-9]{3,}")


def timestamp():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def stage_dir(root, stage):
    return root / f"{STAGES[stage][0]}-{stage}"


def stage_records(root, stage):
    records = []
    for directory in stage_dir(root, stage).glob("v*"):
        if VERSION.fullmatch(directory.name) and directory.is_dir():
            records.append(read_record(directory))
    return sorted(records, key=lambda record: int(record["version"][1:]))


def read_record(directory):
    record = json.loads((directory / "record.json").read_text(encoding="utf-8"))
    record["file"] = str(directory / record["filename"])
    if not Path(record["file"]).is_file():
        raise ValueError(f"稿件文件缺失：{record['file']}")
    record["approved"] = (directory / "approved").is_file()
    return record


def find_record(root, ref):
    stage, separator, version = ref.partition("@")
    if not separator or stage not in STAGES or not VERSION.fullmatch(version):
        raise ValueError(f"版本引用应为 阶段@vNNN：{ref}")
    directory = stage_dir(root, stage) / version
    if not (directory / "record.json").is_file():
        raise ValueError(f"找不到版本：{ref}")
    return read_record(directory)


def save(root, args):
    data = args.input.read_bytes()
    if not data.decode("utf-8-sig").strip():
        raise ValueError("稿件为空。")
    extension = args.input.suffix.lower()
    valid_extensions = {".md", ".fountain"} if args.stage == "screenplay" else {".md"}
    if extension not in valid_extensions:
        raise ValueError("阶段稿使用 .md，正文另可使用 .fountain。")
    if args.coverage == "partial" and not args.scope:
        raise ValueError("部分稿需要用 --scope 记录实际覆盖范围。")

    basis = list(dict.fromkeys(args.basis))
    for ref in basis:
        if find_record(root, ref)["stage"] == args.stage:
            raise ValueError(f"同一阶段的前稿请用 --parent：{ref}")
    if args.parent and find_record(root, args.parent)["stage"] != args.stage:
        raise ValueError("--parent 必须来自同一阶段。")

    directory = stage_dir(root, args.stage)
    directory.mkdir(parents=True, exist_ok=True)
    number, label = STAGES[args.stage]
    # Publish the source and its metadata together. Concurrent saves retry the
    # version number if another writer published into the same slot first.
    with tempfile.TemporaryDirectory(prefix=".pending-", dir=directory) as temporary:
        bundle = Path(temporary) / "version"
        bundle.mkdir()
        while True:
            versions = stage_records(root, args.stage)
            next_version = int(versions[-1]["version"][1:]) + 1 if versions else 1
            version = f"v{next_version:03d}"
            destination = directory / version
            filename = f"{number}-{label}-{version}{extension}"
            record = {
                "ref": f"{args.stage}@{version}",
                "stage": args.stage,
                "version": version,
                "filename": filename,
                "created": timestamp(),
                "coverage": args.coverage,
                "scope": args.scope or "整阶段",
                "parent": args.parent,
                "basis": basis,
                "sources": args.source,
                "change": args.change,
            }
            (bundle / filename).write_bytes(data)
            (bundle / "record.json").write_text(
                json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            if args.approved:
                (bundle / "approved").write_text(timestamp() + "\n", encoding="utf-8")
            try:
                bundle.rename(destination)
            except OSError as error:
                if error.errno not in {errno.EEXIST, errno.ENOTEMPTY, errno.EACCES}:
                    raise
                if not (destination / "record.json").is_file():
                    raise
                (bundle / filename).unlink()
            else:
                return read_record(destination)


def accept(root, ref):
    record = find_record(root, ref)
    marker = Path(record["file"]).parent / "approved"
    try:
        with marker.open("x", encoding="utf-8") as output:
            output.write(timestamp() + "\n")
    except FileExistsError:
        pass
    return read_record(marker.parent)


def publish(root, record):
    """Make a fresh delivery manifest without changing an immutable draft."""
    files = [{"path": str(Path(record["file"]).resolve())}]
    directory = root / "deliveries"
    directory.mkdir(parents=True, exist_ok=True)
    manifest = directory / f"{record['stage']}-{record['version']}-{uuid4().hex[:12]}.manifest.json"
    with manifest.open("x", encoding="utf-8") as stream:
        json.dump({"version": 1, "files": files}, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    return {**record, "status": "succeeded", "manifest_path": str(manifest), "files": files}


def status(root, history):
    by_stage = {stage: stage_records(root, stage) for stage in STAGES}
    by_ref = {record["ref"]: record for records in by_stage.values() for record in records}
    confirmed = {}
    confirmed_full = {}
    for stage, records in by_stage.items():
        approved = [record for record in records if record["approved"]]
        full = [record for record in approved if record["coverage"] == "full"]
        confirmed[stage] = approved[-1] if approved else None
        confirmed_full[stage] = full[-1] if full else None

    @lru_cache(maxsize=None)
    def recheck(ref):
        candidates = {}
        for basis_ref in by_ref[ref]["basis"]:
            basis = by_ref[basis_ref]
            # A newer fragment does not replace a complete confirmed baseline.
            latest = confirmed_full[basis["stage"]]
            if basis["coverage"] == "partial":
                latest = confirmed[basis["stage"]]
            if latest and int(latest["version"][1:]) > int(basis["version"][1:]):
                candidates[basis_ref] = latest["ref"]
            candidates.update(recheck(basis_ref))
        return candidates

    def summary(record):
        if record is None:
            return None
        return {**record, "recheck": recheck(record["ref"])}

    result = {}
    for stage, records in by_stage.items():
        data = {
            "latest": summary(records[-1]) if records else None,
            "confirmed": summary(confirmed[stage]),
            "confirmed_full": summary(confirmed_full[stage]),
        }
        if history:
            data["history"] = [summary(record) for record in records]
        result[stage] = data
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    actions = parser.add_subparsers(dest="action", required=True)
    listing = actions.add_parser("status", help="列出当前稿、确认稿及引用复核项")
    listing.add_argument("--history", action="store_true")

    saving = actions.add_parser("save", help="保存阶段的新版本")
    saving.add_argument("stage", choices=STAGES)
    saving.add_argument("input", type=Path)
    saving.add_argument("--coverage", choices=("full", "partial"), default="full")
    saving.add_argument("--scope")
    saving.add_argument("--parent")
    saving.add_argument("--basis", action="append", default=[])
    saving.add_argument("--source", action="append", default=[])
    saving.add_argument("--change")
    saving.add_argument("--approved", action="store_true")

    accepting = actions.add_parser("accept", help="确认一个已有版本")
    accepting.add_argument("ref")
    publishing = actions.add_parser("publish", help="为已有版本生成新的文件交付清单")
    publishing.add_argument("ref")

    args = parser.parse_args()
    root = args.project.expanduser().resolve()
    try:
        if args.action == "save":
            result = publish(root, save(root, args))
        elif args.action == "accept":
            result = accept(root, args.ref)
        elif args.action == "publish":
            result = publish(root, find_record(root, args.ref))
        else:
            result = status(root, args.history)
    except (OSError, ValueError, KeyError) as error:
        parser.exit(2, f"项目台账：{error}\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
