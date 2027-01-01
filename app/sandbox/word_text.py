"""Standalone Word text extraction, forced by the API before model execution.

DOCX uses only Python's standard library. Legacy DOC conversion uses the
sandbox's LibreOffice Writer. DOCX relationships are not dereferenced.
"""

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile


MAX_TEXT_BYTES = 32 * 1024 * 1024
MAX_XML_BYTES = 64 * 1024 * 1024
MAX_ZIP_BYTES = 128 * 1024 * 1024
MAX_ZIP_ENTRIES = 4096
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
STRICT_W = "{http://purl.oclc.org/ooxml/wordprocessingml/main}"


class ExtractionError(Exception):
    pass


def clean(text):
    return "".join(c for c in text if c.isprintable() or c in "\n\t").strip()


def paragraph_text(node):
    if node.tag == W + "del":
        return ""
    if node.tag == W + "t":
        return node.text or ""
    if node.tag == W + "tab":
        return "\t"
    if node.tag in {W + "br", W + "cr"}:
        return "\n"
    return "".join(paragraph_text(child) for child in node)


def body_blocks(node):
    for child in node:
        if child.tag == W + "p":
            text = clean(paragraph_text(child))
            if text:
                yield dict(type="paragraph", text=text)
        elif child.tag == W + "tbl":
            rows = []
            for row in child.findall(W + "tr"):
                cells = []
                for cell in row.findall(W + "tc"):
                    # Keep nested table text as part of the containing cell.
                    cells.append("\n".join(clean(paragraph_text(p)) for p in cell.iter(W + "p")))
                if cells:
                    rows.append(cells)
            if rows:
                yield dict(type="table", rows=rows)
        elif child.tag not in {W + "del", W + "sectPr"}:
            # Structured document tags can wrap otherwise ordinary paragraphs.
            yield from body_blocks(child)


def read_docx(source):
    blocks, xml_bytes = [], 0
    try:
        with ZipFile(source) as archive:
            entries = archive.infolist()
            if len(entries) > MAX_ZIP_ENTRIES or sum(i.file_size for i in entries) > MAX_ZIP_BYTES:
                raise ExtractionError("limit_exceeded")
            names = [i.filename for i in entries]
            if len(set(names)) != len(names) or "word/document.xml" not in names:
                raise ExtractionError("invalid_word")
            parts = ["word/document.xml"] + sorted(name for name in names if re.fullmatch(
                r"word/(?:header\d+|footer\d+|footnotes|endnotes)\.xml", name))
            for part in parts:
                xml_bytes += archive.getinfo(part).file_size
                if xml_bytes > MAX_XML_BYTES:
                    raise ExtractionError("limit_exceeded")
                data = archive.read(part)
                if b"<!DOCTYPE" in data or b"<!ENTITY" in data:
                    raise ExtractionError("invalid_word")
                node = ET.fromstring(data)
                # Strict and transitional OOXML have the same Word text model.
                for item in node.iter():
                    if item.tag.startswith(STRICT_W):
                        item.tag = W + item.tag[len(STRICT_W):]
                if part == "word/document.xml":
                    body = node.find(W + "body")
                    if body is None:
                        raise ExtractionError("invalid_word")
                    blocks.extend(body_blocks(body))
                else:
                    text = "\n".join(clean(paragraph_text(p)) for p in node.iter(W + "p"))
                    if text.strip():
                        blocks.append(dict(type="supplement", source_part=part, text=text.strip()))
    except (BadZipFile, ET.ParseError, KeyError, RuntimeError):
        raise ExtractionError("invalid_word") from None
    size = 0
    for block in blocks:
        text = block.get("text", "") or "\n".join("\t".join(row) for row in block.get("rows", []))
        size += len(text.encode("utf-8"))
        if size > MAX_TEXT_BYTES:
            raise ExtractionError("limit_exceeded")
    if not any(c.isalnum() for block in blocks for c in (
            block.get("text", "") or " ".join(" ".join(row) for row in block.get("rows", [])))):
        raise ExtractionError("no_text")
    return blocks


def convert_doc(source, workdir, office_command):
    if not shutil.which(office_command):
        raise ExtractionError("office_missing")
    with source.open("rb") as stream:
        if stream.read(8) != b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
            raise ExtractionError("invalid_word")
    profile = workdir / "profile"
    (profile / "user").mkdir(parents=True)
    (profile / "user/registrymodifications.xcu").write_text(
        '<oor:items xmlns:oor="http://openoffice.org/2001/registry">'
        '<item oor:path="/org.openoffice.Office.Common/Security/Scripting">'
        '<prop oor:name="MacroSecurityLevel" oor:op="fuse"><value>3</value></prop>'
        '</item></oor:items>', encoding="utf-8")
    converted = workdir / "converted"
    converted.mkdir()
    try:
        result = subprocess.run([office_command, "-env:UserInstallation=" + profile.as_uri(),
            "--headless", "--nologo", "--nodefault", "--nofirststartwizard", "--convert-to",
            "docx:Office Open XML Text", "--outdir", str(converted), str(source)],
            capture_output=True, timeout=90, env={**os.environ, "SAL_USE_VCLPLUGIN": "svp"})
    except subprocess.TimeoutExpired:
        raise ExtractionError("conversion_failed") from None
    output = converted / (source.stem + ".docx")
    if result.returncode or not output.is_file():
        raise ExtractionError("conversion_failed")
    if output.stat().st_size > MAX_ZIP_BYTES:
        raise ExtractionError("limit_exceeded")
    return output


def limit_memory():
    import resource
    _, hard = resource.getrlimit(resource.RLIMIT_AS)
    limit = min(1024 * 1024 * 1024, hard) if hard != resource.RLIM_INFINITY else 1024 * 1024 * 1024
    resource.setrlimit(resource.RLIMIT_AS, (limit, hard))


def extract(source, root, expected_sha, max_input_bytes, kind, office_command):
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
    with TemporaryDirectory(prefix="word-text-") as staging:
        temp = Path(staging)
        docx = convert_doc(source, temp, office_command) if kind == "doc" else source
        # Do not impose Python's address-space cap on the LibreOffice child.
        limit_memory()
        blocks = read_docx(docx)
        with (temp / "document.md").open("w", encoding="utf-8") as out:
            for block in blocks:
                if block["type"] == "table":
                    width = max(map(len, block["rows"]))
                    out.write("| " + " | ".join(f"列 {n}" for n in range(1, width + 1)) + " |\n")
                    out.write("| " + " | ".join("---" for _ in range(width)) + " |\n")
                    for row in block["rows"]:
                        cells = [c.replace("|", "\\|").replace("\n", "<br>") for c in row]
                        out.write("| " + " | ".join(cells + [""] * (width - len(cells))) + " |\n")
                else:
                    out.write(block["text"])
                out.write("\n\n")
        warnings = ["仅提取正文、表格文字及页眉页脚和脚注文字；不识别图片，不还原完整排版。",
                    "Word 页码依赖排版，本次提取不提供可靠页码。"]
        (temp / "structure.json").write_text(json.dumps(dict(format=kind, blocks=blocks,
            page_numbers_available=False, warnings=warnings), ensure_ascii=False), encoding="utf-8")
        root.mkdir(parents=True, exist_ok=True)
        files = {}
        for name in ("document.md", "structure.json"):
            if (root / name).resolve() != root / name:
                raise ExtractionError("source_changed")
            data = (temp / name).read_bytes()
            if len(data) > MAX_ZIP_BYTES:
                raise ExtractionError("limit_exceeded")
            if name == "document.md":
                line_count = data.count(b"\n")
            (root / name).write_bytes(data)
            files[name] = dict(size_bytes=len(data), sha256=hashlib.sha256(data).hexdigest())
            if name == "document.md":
                files[name]["total_chars"] = len(data.decode("utf-8"))
    return dict(status="ready", line_count=line_count, warnings=warnings, files=files)


def main():
    try:
        output = extract(sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4]), sys.argv[5], sys.argv[6])
    except ExtractionError as exc:
        output = dict(status="failed", error=str(exc))
    except MemoryError:
        output = dict(status="failed", error="limit_exceeded")
    except Exception:
        output = dict(status="failed", error="invalid_word")
    print(json.dumps(output, ensure_ascii=False))
    return 0 if output["status"] == "ready" else 1


if __name__ == "__main__":
    raise SystemExit(main())
