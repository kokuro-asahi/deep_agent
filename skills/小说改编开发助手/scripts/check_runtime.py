"""Check the actual sandbox imports and bundled fonts used by the skill."""
import argparse
from pathlib import Path

from cjk_fonts import register_reportlab_cjk_fonts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("profile", choices=["core", "docx"], nargs="?", default="core")
    args = parser.parse_args()
    try:
        from PIL import ImageFont
        register_reportlab_cjk_fonts()
        fonts = Path(__file__).resolve().parents[1] / "assets/fonts"
        for weight in ("Regular", "Bold"):
            ImageFont.truetype(str(fonts / f"NotoSansSC-{weight}.ttf"), 26)
        if args.profile == "docx":
            from docx import Document
            Document()
    except Exception as error:
        parser.exit(1, f"环境检查失败：{error}\n")
    print(f"环境检查通过（{args.profile}）")


if __name__ == "__main__":
    main()
