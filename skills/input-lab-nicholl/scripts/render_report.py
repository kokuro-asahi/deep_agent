"""Build the approved Nicholl screenplay PDF from a finished Markdown report."""

from argparse import ArgumentParser
from contextlib import redirect_stdout
from io import BytesIO
import json
from pathlib import Path
import re
import runpy
import sys
from tempfile import TemporaryDirectory

from pypdf import PdfReader, PdfWriter


SCRIPT = Path(__file__).resolve().parent
ASSETS = SCRIPT.parent / "assets"
NOTE = (
    "本报告由 AI 辅助生成，供剧本评估与改稿参考。",
    "重要创作判断请结合原稿并由人工复核。",
)


def normalize(text):
    return re.sub(r"\s+", "", text or "")


def render(component, source, output, *extra):
    original_argv = sys.argv
    try:
        sys.argv = [
            str(SCRIPT / component), str(source), str(ASSETS / "academy-gold.png"),
            str(ASSETS / "yingpu-white.png"), str(output), *map(str, extra),
        ]
        # Component diagnostics belong on stderr; stdout is the delivery contract.
        with redirect_stdout(sys.stderr):
            runpy.run_path(sys.argv[0], run_name="__main__")
    except Exception as error:
        detail = str(error) or "原稿字段、分项数值或分页与模板预期不一致"
        raise ValueError(f"{component} 渲染失败。{detail}") from error
    finally:
        sys.argv = original_argv
    return PdfReader(output)


def add_bookmarks(writer, diagnosis, back, tail_offset):
    writer.add_outline_item("封面", 0)
    writer.add_outline_item("稿件信息与五维评分", 1)
    writer.add_outline_item("整稿综合判断", 2)
    marker = "尼科尔五维深度诊断"
    first = next(
        (index for index, page in enumerate(diagnosis.pages)
         if marker in normalize(page.extract_text())), 0
    )
    writer.add_outline_item(marker, 2 + first)
    if len(back.outline) != 3:
        raise ValueError("报告后半部分缺少与第四、五、六节对应的书签")
    for entry in back.outline:
        destination = back.get_destination_page_number(entry)
        if destination < 0:
            raise ValueError(f"章节书签没有有效目标页。{entry.title}")
        writer.add_outline_item(entry.title, tail_offset + destination)


def verify(reader):
    cover = normalize(reader.pages[0].extract_text())
    if any(normalize(line) not in cover for line in NOTE):
        raise ValueError("封面缺少 AI 辅助评估说明")
    for page_number, page in enumerate(reader.pages[1:], 1):
        text = page.extract_text().rstrip()
        if not text.endswith(f"{page_number:02d}"):
            raise ValueError(f"报告页码与版式不一致。第 {page_number} 页")


def build(source, output):
    text = source.read_text(encoding="utf-8-sig")
    title = re.search(r"^#\s+《(.+?)》\s*剧本评估报告", text, re.M)
    if not title:
        raise ValueError("Markdown 首行需要片名标题，如 # 《片名》剧本评估报告")

    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="nicholl-render-") as working:
        temp = Path(working)
        cover = render("render_cover.py", source, temp / "cover.pdf")
        details = render("render_first_page.py", source, temp / "scorecard.pdf")
        diagnosis = render("render_diagnosis_pages.py", source, temp / "diagnosis.pdf")
        if len(cover.pages) != 1 or len(details.pages) != 1:
            raise ValueError("封面与评分速览必须各占一页")
        tail_offset = 2 + len(diagnosis.pages)
        back = render("render_back_pages.py", source, temp / "back.pdf", tail_offset)
        writer = PdfWriter()
        for item in (cover, details, diagnosis, back):
            writer.append(item, import_outline=False)
        add_bookmarks(writer, diagnosis, back, tail_offset)
        writer.add_metadata({
            "/Title": f"《{title.group(1)}》电影剧本评估报告",
            "/Author": "影谱",
            "/Subject": "尼科尔五维评估 · 影谱独立评估 · 学院标志 ©A.M.P.A.S.®",
        })
        expected_pages = len(writer.pages)
        buffer = BytesIO()
        writer.write(buffer)
        buffer.seek(0)
        final = PdfReader(buffer)
        if len(final.pages) != expected_pages:
            raise ValueError("合订页数与分段 PDF 不一致")
        verify(final)
        with output.open("xb") as stream:
            stream.write(buffer.getbuffer())
    return expected_pages


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="定稿 Markdown 文件")
    parser.add_argument("-o", "--output", type=Path, help="输出路径，默认与 Markdown 同名")
    parser.add_argument("--manifest", type=Path, help="新的文件交付清单路径")
    args = parser.parse_args()
    source = args.source.expanduser().resolve()
    output = (args.output or source.with_suffix(".pdf")).expanduser().resolve()
    if source.suffix.lower() != ".md" or not source.is_file():
        parser.error("需要可读的 .md 源文件")
    if output.suffix.lower() != ".pdf":
        parser.error("输出路径的扩展名须为 .pdf")
    manifest_path = (args.manifest or output.with_suffix(".manifest.json")).expanduser().resolve()
    if manifest_path.suffix.lower() != ".json" or manifest_path in (source, output):
        parser.error("交付清单须为独立的 .json 文件")
    if output.exists() or manifest_path.exists():
        parser.error("输出或交付清单已有文件，请选择新路径")
    try:
        count = build(source, output)
        files = [{"path": str(source)}, {"path": str(output)}]
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        with manifest_path.open("x", encoding="utf-8") as stream:
            json.dump({"version": 1, "files": files}, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")
    print(json.dumps({"status": "succeeded", "path": str(output), "pages": count,
                      "manifest_path": str(manifest_path), "files": files}, ensure_ascii=False))


if __name__ == "__main__":
    main()
