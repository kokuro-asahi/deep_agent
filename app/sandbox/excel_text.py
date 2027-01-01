"""Standalone sandbox extractor. Never execute macros or evaluate formulas."""

import hashlib
import json
from pathlib import Path
import resource
import sys
from zipfile import ZipFile

MAX_TEXT = 32 * 1024 * 1024
MAX_OUTPUT = 128 * 1024 * 1024


class ExtractionError(Exception):
    pass


def xlsx_sheets(stream):
    import defusedxml.ElementTree  # Require safe XML parsing in the sandbox.
    from openpyxl import load_workbook

    with ZipFile(stream) as archive:
        entries = archive.infolist()
        if len(entries) > 4096 or sum(entry.file_size for entry in entries) > MAX_OUTPUT:
            raise ExtractionError("limit_exceeded")
    book = load_workbook(stream, read_only=True, keep_links=False)
    try:
        for sheet in book.worksheets:
            # Ignore stale worksheet dimensions, including inflated empty ranges.
            sheet.reset_dimensions()
            yield sheet.title, sheet.sheet_state, xlsx_rows(sheet)
    finally:
        book.close()


def xlsx_rows(sheet):
    for row in sheet.iter_rows():
        values = {}
        for cell in row:
            value = cell.value
            if value is None or value == "":
                continue
            if cell.data_type == "f":
                value = {"formula": getattr(value, "text", value if isinstance(value, str) else None)}
            values[cell.coordinate] = value
        if values:
            yield values


def xls_sheets(stream):
    import xlrd

    with xlrd.open_workbook(file_contents=stream.read(), on_demand=True, ragged_rows=True) as book:
        for index in range(book.nsheets):
            sheet = book.sheet_by_index(index)
            yield sheet.name, ("visible", "hidden", "veryHidden")[sheet.visibility], xls_rows(sheet, book)
            book.unload_sheet(index)


def xls_rows(sheet, book):
    import xlrd

    for r in range(sheet.nrows):
        values = {}
        for c, cell in enumerate(sheet.row(r)):
            value = cell.value
            if value == "":
                continue
            if cell.ctype == xlrd.XL_CELL_DATE:
                value = xlrd.xldate_as_datetime(value, book.datemode)
                if 0 <= cell.value < 1:
                    value = value.time()
            elif cell.ctype == xlrd.XL_CELL_BOOLEAN:
                value = bool(value)
            elif cell.ctype == xlrd.XL_CELL_ERROR:
                value = xlrd.error_text_from_code.get(value, "#ERROR!")
            values[xlrd.cellname(r, c)] = value
        if values:
            yield values


def encode(value):
    return json.dumps(value, ensure_ascii=False, default=str, allow_nan=False).encode()


def extract(source, root, expected_sha, max_bytes, kind):
    if (source.resolve() != source or not source.is_relative_to("/workspace/uploads")
            or root.resolve() != root or not root.is_relative_to("/workspace/parsed")):
        raise ExtractionError("source_changed")
    if source.stat().st_size > max_bytes:
        raise ExtractionError("limit_exceeded")
    reader = xlsx_sheets if kind == "xlsx" else xls_sheets
    warnings = ["包含隐藏工作表及隐藏行列，不保留显示格式，不执行宏或重算公式。",
                "公式以文本保留，不含计算结果。" if kind == "xlsx" else "仅读取保存的单元格值，公式结果可能过期或缺失。"]
    markdown = bytearray()
    sheets = []
    count = 0
    with source.open("rb") as stream:
        digest = hashlib.sha256()
        for chunk in iter(lambda: stream.read(65536), b""):
            digest.update(chunk)
        if digest.hexdigest() != expected_sha:
            raise ExtractionError("source_changed")
        stream.seek(0)
        for name, state, rows in reader(stream):
            markdown.extend(f"## {name} ({state})\n\n".encode())
            cells = {}
            for row in rows:
                count += len(row)
                markdown.extend(encode(row) + b"\n")
                if len(markdown) > MAX_TEXT or count > 500000:
                    raise ExtractionError("limit_exceeded")
                cells.update(row)
            sheets.append(dict(name=name, state=state, cells=cells))
    if not count:
        raise ExtractionError("empty_excel")
    structure = encode(dict(sheets=sheets, warnings=warnings))
    if len(structure) > MAX_OUTPUT:
        raise ExtractionError("limit_exceeded")
    root.mkdir(parents=True, exist_ok=True)
    files = {}
    for name, data in (("document.md", markdown), ("structure.json", structure)):
        target = root / name
        if target.resolve() != target:
            raise ExtractionError("source_changed")
        target.write_bytes(data)
        files[name] = dict(size_bytes=len(data), sha256=hashlib.sha256(data).hexdigest())
        if name == "document.md":
            files[name]["total_chars"] = len(data.decode("utf-8"))
    return dict(status="ready", sheet_count=len(sheets), cell_count=count, warnings=warnings, files=files)


if __name__ == "__main__":
    try:
        _, hard = resource.getrlimit(resource.RLIMIT_AS)
        limit = 1024 ** 3
        resource.setrlimit(resource.RLIMIT_AS, (limit if hard == resource.RLIM_INFINITY else min(limit, hard), hard))
        output = extract(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3], int(sys.argv[4]), sys.argv[5])
    except ExtractionError as exc:
        output = dict(status="failed", error=str(exc))
    except ImportError:
        output = dict(status="failed", error="excel_missing")
    except MemoryError:
        output = dict(status="failed", error="limit_exceeded")
    except Exception:
        output = dict(status="failed", error="invalid_excel")
    print(json.dumps(output, ensure_ascii=False))
    raise SystemExit(0 if output["status"] == "ready" else 1)
