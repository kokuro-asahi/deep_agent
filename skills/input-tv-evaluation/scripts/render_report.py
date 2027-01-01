"""Render the v2.1 template offline and publish only a complete report."""
import json
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

try:
    from playwright.sync_api import Error as PlaywrightError, sync_playwright
except ModuleNotFoundError as exc:
    raise SystemExit(f"沙盒缺少依赖 {exc.name}，请核对 v6 镜像并新建沙盒。禁止在线安装或改用简化报告。") from exc
from pypdf import PdfReader

from tv_template import render_html
from validate_tv_report import validate


# DOM index 0 is the cover. Remaining indices match printed page numbers.
PAGE_PARTS = (
    "meta verdict", "basic_info meta", "basic_info", "character_map", "verdict perspectives",
    "story_review char_review benchmarks_10", "struct_pros struct_cons episodes",
    "market_temp comps policy_window swot", "compliance", "revisions", "next_steps",
    "appendix_ip", "appendix_story", "appendix_char", "appendix_struct",
)


def render(data, pdf):
    # AGS command sessions may lack the image's browser path.
    browser_dir = Path("/opt/ms-playwright")
    if browser_dir.is_dir():
        os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(browser_dir)
    with TemporaryDirectory() as tmp, sync_playwright() as playwright:
        source = Path(tmp) / "report.html"
        source.write_text(render_html(data), encoding="utf-8")
        try:
            browser = playwright.chromium.launch()
        except PlaywrightError as exc:
            reason = str(exc).splitlines()[0]
            raise SystemExit(f"内置 Chromium 启动失败，核对 v6 沙盒和浏览器路径。禁止在线安装或改用简化报告。{reason}") from None
        page = browser.new_page(viewport={"width": 794, "height": 1123}, offline=True)
        page.goto(source.as_uri())
        failures = page.evaluate("""async (parts) => {
            await document.fonts.ready;
            const errors = Array.from(document.fonts)
                .filter(font => font.status === 'error').map(font => font.family);
            if (Array.from(document.images).some(img => !img.naturalWidth))
                errors.push('Logo');
            document.querySelectorAll('.page').forEach((el, i) => {
                const extra = el.scrollHeight - el.clientHeight;
                const width = el.scrollWidth - el.clientWidth;
                if (extra > 2 || width > 2) {
                    const sources = parts[i].split(' ').map(key => key + '.json').join('、');
                    errors.push('P' + i + ' 内容溢出，高 ' + extra + 'px，宽 ' + width +
                                'px，请共同核对并精简 ' + sources);
                }
            });
            return errors;
        }""", PAGE_PARTS)
        if failures:
            raise SystemExit("排版检查失败 " + ", ".join(failures))
        page.pdf(path=str(pdf), format="A4", print_background=True, prefer_css_page_size=True)
        browser.close()


def write_companion_md(data: dict, md_out: Path):
    m = data["meta"]
    cmd = data["companion_md"]
    parts = [
        f"# 配套附卷｜{m['title'].replace('<br>', ' ')}（人物关系明细、供稿范围内的剧本剖解与信源留档）\n",
        f"> 本文件为主报告 PDF 的配套原始工作底稿（审稿范围：{m['sample_scope']}），完整保留全套人物关系明细表、供稿范围内的剧本剖解表及公开信息检索留档，供编剧与审核人员查证。\n",
        "\n---\n\n",
        "## 一、完整人物关系梳理表\n\n",
        cmd.get("character_relations_md", "").strip(),
        "\n\n---\n\n",
        "## 二、剧本剖解表（按实际供稿范围整理）\n\n",
        cmd.get("scene_dissection_md", "").strip(),
        "\n\n---\n\n",
        "## 三、公开信息检索信源留档\n\n",
        cmd.get("sources_md", "").strip(),
        "\n",
    ]
    md_out.parent.mkdir(parents=True, exist_ok=True)
    md_out.write_text("\n".join(parts), encoding="utf-8")


def main(source, directory):
    data = json.loads(source.read_text(encoding="utf-8"))
    errors, warnings = validate(data)
    if errors:
        sys.exit("\n".join(errors))
    directory = directory.resolve()
    directory.mkdir()
    pdf = directory / (directory.name + ".pdf")
    md = directory / (directory.name + "附卷.md")
    render(data, pdf)
    pages = len(PdfReader(pdf).pages)
    if pages != 15:
        raise SystemExit(f"预期 15 页，实际 {pages} 页")
    write_companion_md(data, md)
    files = [{"path": str(path)} for path in (pdf, md)]
    manifest = directory / "manifest.json"
    manifest.write_text(json.dumps({"version": 1, "files": files}, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(dict(status="succeeded", path=str(pdf), pages=pages, warnings=warnings,
                          files=files, manifest_path=str(manifest)), ensure_ascii=False))


if __name__ == "__main__":
    main(*map(Path, sys.argv[1:]))
