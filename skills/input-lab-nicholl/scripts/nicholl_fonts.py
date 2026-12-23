"""Load the original font bytes without writing to the read-only skill."""
from io import BytesIO
import lzma
from pathlib import Path

from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont


def register_font(name, weight):
    # The four rendering stages share one ReportLab registry via runpy.
    if name in pdfmetrics.getRegisteredFontNames():
        return
    path = Path(__file__).resolve().parent.parent / "assets" / "fonts" / f"NotoSansSC-{weight}.ttf.xz"
    with lzma.open(path, "rb") as font:
        pdfmetrics.registerFont(TTFont(name, BytesIO(font.read())))
