"""小说改编固定入口。只生成交付清单，发布仍由框架执行。"""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from merge_chunks import collect_chunks, merge
from preparation import expand_analysis, prepare_report, prepare_tasks, save
from validate_final import load_object, validate_workspace


def deliver(root, title):
    # Sandbox runs on Linux. Keep the lock inode stable across invocations.
    import fcntl

    with (root / ".deliver.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("[SKIP] 同一目录已有 deliver 正在执行，请等待原调用结果，勿重复提交。")
            return
        _deliver(root, title)


def _deliver(root, title):
    manifest = root / "delivery_manifest.json"
    manifest.unlink(missing_ok=True)
    if (root / "analysis.json").exists():
        for name, data in expand_analysis(root).items():
            save(root / (name + ".json"), data)
    errors, warnings = validate_workspace(root)
    for warning in warnings:
        print(f"[WARN] {warning}")
    if errors:
        if (root / "analysis.json").exists():
            for target, source in (("plot_points", "plot_takeaway"), ("key_scenes", "scene_takeaway")):
                errors = [err.replace(f"{target}.section_takeaway", f"analysis.json 的 {source}") for err in errors]
        raise ValueError("\n".join(errors))
    if any(c in title for c in "/\\\r\n\0"):
        raise ValueError("user_intent.book_title 含路径分隔符或非法字符，请核对书名")

    # Keep rendering dependencies out of split and merge.
    from export_ai_sources import export_sources
    from generate_pdf_report import EditorialPDFBuilder, register_reportlab_cjk_fonts

    output = root / "交付"
    output.mkdir(exist_ok=True)
    with TemporaryDirectory(dir=root) as tmp:
        pdf = Path(tmp) / f"《{title}》影视化改编开发评估报告.pdf"
        builder = EditorialPDFBuilder(root, *register_reportlab_cjk_fonts("SkillPDF"))
        pages, _ = builder.build(pdf)
        files = [pdf, *export_sources(root, Path(tmp))]
        paths = [file.replace(output / file.name) for file in files]
    payload = {"version": 1, "files": [{"path": str(path)} for path in paths]}
    manifest.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[PASS] PDF 共 {pages} 页，附件两份。清单已生成，禁止重写。抽查后直接调用 publish_sandbox_files，manifest_path={manifest}")


def run(stage, root, batch_size=None):
    intent = load_object(root / "user_intent.json")
    if not isinstance(intent.get("book_title"), str) or not intent["book_title"].strip():
        raise ValueError("请在 user_intent.json 填写 book_title")
    web = intent.get("execution_profile") == "web"
    chunks = root / ("web-chunks" if web else "chunks")
    results = root / "extractions"
    mapping = root / "extractions.json"
    # Never leave a stale "all verified" snapshot after a failed recheck.
    if stage in ("split", "status", "merge"):
        (root / "workflow_state.json").unlink(missing_ok=True)
    if stage in ("split", "status"):
        source = intent.get("novel_file")
        if not isinstance(source, str) or not source.strip():
            raise ValueError("请在 user_intent.json 填写 novel_file 原文路径")
        if stage == "status" and not (chunks / "split_manifest.json").exists():
            raise ValueError("未找到分块清单，请先执行 split")
        subprocess.run([sys.executable, str(Path(__file__).with_name("split_novel.py")),
                        str(root / source), str(chunks), "--profile", "web" if web else "default"],
                       check=True)
        if not mapping.exists():
            results.mkdir(exist_ok=True)
        pending = []
        source = mapping if mapping.exists() else results
        total = load_object(chunks / "split_manifest.json")["chunk_count"]
        issues = {}
        collect_chunks(chunks, source, pending=pending, issues=issues)
        tasks = sorted((Path(name).stem for name in pending), key=lambda stem: int(stem[6:]))
        if stage == "split" or any(not (root / "tasks" / f"{task}.json").is_file() for task in tasks):
            prepare_tasks(chunks)
        state = {"total": total, "verified": total - len(tasks), "pending": tasks}
        state["issues"] = issues
        # The sandbox receives the same per-user limit as the scheduler.
        capacity = os.getenv("SUBAGENT_CONCURRENCY")
        if capacity is not None:
            batch_size = min(batch_size or 16, max(1, int(capacity)))
        elif batch_size is None:
            batch_size = 4
        state["next_batch"] = tasks[:batch_size]
        save(root / "workflow_state.json", state)
        print(f"提取来源 {source}，已验证 {state['verified']}/{total} 块。")
        for task in state["next_batch"]:
            if task in issues:
                print(f"{task} 仅修复现有文件：{issues[task][:400]}")
            else:
                print(f"{task} 缺失，请补提取")
        if not tasks:
            print("分块齐全，无需重派。")
    elif stage == "merge":
        # Existing explicitly mapped tasks retain their original source of truth.
        source = mapping if mapping.exists() else results
        print(f"提取来源 {source}")
        merge(chunks, source, root)
        total = load_object(chunks / "split_manifest.json")["chunk_count"]
        save(root / "workflow_state.json", {"total": total, "verified": total, "pending": []})
        prepare_report(root, intent)
        print(f"先读 {root / 'analysis_digest.md'}。public_opinion.json 的 has_public_feedback 必须为布尔值，"
              "tags 每项使用 label、sentiment（positive/neutral/negative）、tier（整数 1–3），不用 weight。")
        if (root / "analysis.json").exists():
            print("填写 overview.json、adaptation.json、public_opinion.json、analysis.json。"
                  "保留全部场景，全书 must_keep=true 最多 12 场，可用 select_novel_scenes 设置完整名单。填好 analysis.json 的 plot_takeaway 和 scene_takeaway。最后两章由 deliver 自动生成，不要手写 plot_points.json 或 key_scenes.json。")
        else:
            print("沿用已有五份报告 JSON，完成后执行 deliver。")
    else:
        deliver(root, intent.get("book_title"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("split", "status", "merge", "deliver"))
    parser.add_argument("work_dir", type=Path, nargs="?", default=Path("/workspace/novel-adaptation"))
    parser.add_argument("--batch-size", type=int, help="用户指定的更小批量，默认按并发上限自动计算")
    args = parser.parse_intermixed_args()
    if args.batch_size is not None and not 1 <= args.batch_size <= 16:
        parser.error("--batch-size 范围为 1–16")
    try:
        run(args.stage, args.work_dir.resolve(), args.batch_size)
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"[FAIL] {exc}\n修正后重跑 {args.stage}，保留已完成的其他步骤。未修正前勿重复或并发提交。\n")


if __name__ == "__main__":
    main()
