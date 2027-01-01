"""Standalone text-only PDF extractor executed inside the session sandbox.

Uses preinstalled pypdf; no network calls, image rendering or recognition.
Stdout contains only status metadata, never document text.
"""

import hashlib
import json
import logging
from pathlib import Path
import sys
from tempfile import TemporaryDirectory


MAX_PAGES = 5000
MAX_TEXT_BYTES = 32 * 1024 * 1024
MAX_OUTPUT_BYTES = 128 * 1024 * 1024


class ExtractionError(Exception):
    pass


def extract(source, root, expected_sha, max_input_bytes):
    try:
        from pypdf import PdfReader
    except ImportError:
        raise ExtractionError("dependency_missing") from None
    logging.getLogger("pypdf").setLevel(logging.CRITICAL)
    source, root = Path(source), Path(root)
    if (source.resolve() != source or not source.is_relative_to("/workspace/uploads")
            or root.resolve() != root or not root.is_relative_to("/workspace/parsed")):
        raise ExtractionError("source_changed")
    if source.stat().st_size > max_input_bytes:
        raise ExtractionError("limit_exceeded")
    digest = hashlib.sha256()
    with source.open("rb") as stream:
        for chunk in iter(lambda: stream.read(64 * 1024), b""):
            digest.update(chunk)
        if digest.hexdigest() != expected_sha:
            raise ExtractionError("source_changed")
        stream.seek(0)
        reader = PdfReader(stream)
        if reader.is_encrypted:
            raise ExtractionError("encrypted")
        count = len(reader.pages)
        if count > MAX_PAGES:
            raise ExtractionError("limit_exceeded")
        pages, failed, text_bytes = [], [], 0
        for number, page in enumerate(reader.pages, 1):
            reason = None
            try:
                text = page.extract_text() or ""
                text = "".join(c for c in text if c.isprintable() or c in "\n\t").strip()
                if not any(c.isalnum() for c in text):
                    text, reason = "", "no_text"
            except MemoryError:
                raise ExtractionError("limit_exceeded") from None
            except Exception:
                text, reason = "", "text_extraction_failed"
            text_bytes += len(text.encode("utf-8"))
            if text_bytes > MAX_TEXT_BYTES:
                raise ExtractionError("limit_exceeded")
            pages.append(dict(page=number, text=text, status=reason or "ok"))
            if reason:
                failed.append(dict(PageNumber=number, reason=reason))
    if count == len(failed):
        raise ExtractionError("invalid_pdf" if any(p["reason"] == "text_extraction_failed" for p in failed) else "no_text")
    root.mkdir(parents=True, exist_ok=True)
    # Complete both files before publishing. The API commits the private cache
    # only after sync and durable storage verification.
    with TemporaryDirectory(prefix="pdf-text-") as staging:
        temp = Path(staging)
        with (temp / "document.md").open("w", encoding="utf-8") as out:
            for page in pages:
                out.write(f"## 第 {page['page']} 页\n\n")
                out.write(page["text"] or "[本页未提取到文字，内容可能缺失]")
                out.write("\n\n")
        (temp / "pages.json").write_text(json.dumps(dict(total_pages=count, pages=pages), ensure_ascii=False),
                                       encoding="utf-8")
        files = {}
        for name in ("document.md", "pages.json"):
            if (root / name).resolve() != root / name:
                raise ExtractionError("source_changed")
            data = (temp / name).read_bytes()
            if len(data) > MAX_OUTPUT_BYTES:
                raise ExtractionError("limit_exceeded")
            # Copy across filesystems (/tmp -> COS mount).
            with (root / name).open("wb") as out:
                out.write(data)
            files[name] = dict(size_bytes=len(data), sha256=hashlib.sha256(data).hexdigest())
            if name == "document.md":
                files[name]["total_chars"] = len(data.decode("utf-8"))
    return dict(status="ready", total_pages=count, success_pages=count - len(failed),
                failed_pages=failed, failed_page_count=len(failed), files=files)


def main():
    import resource
    _, hard = resource.getrlimit(resource.RLIMIT_AS)
    limit = min(1024 * 1024 * 1024, hard) if hard != resource.RLIM_INFINITY else 1024 * 1024 * 1024
    resource.setrlimit(resource.RLIMIT_AS, (limit, hard))
    try:
        output = extract(sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4]))
    except ExtractionError as exc:
        output = dict(status="failed", error=str(exc))
    except MemoryError:
        output = dict(status="failed", error="limit_exceeded")
    except Exception:
        output = dict(status="failed", error="invalid_pdf")
    print(json.dumps(output, ensure_ascii=False))
    return 0 if output["status"] == "ready" else 1


if __name__ == "__main__":
    raise SystemExit(main())
