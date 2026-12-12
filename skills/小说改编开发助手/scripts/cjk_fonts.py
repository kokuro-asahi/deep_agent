"""Register the bundled fonts used by the existing PDF layout."""

from pathlib import Path


def register_reportlab_cjk_fonts(prefix="SkillCJK"):
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont

    directory = Path(__file__).resolve().parent.parent / "assets" / "fonts"
    names = tuple(prefix + suffix for suffix in ("Reg", "Bold", "Disp"))
    for name, filename in zip(names, ("NotoSansSC-Regular.ttf", "NotoSansSC-Bold.ttf", "DingTalk-JinBuTi.ttf")):
        if name not in pdfmetrics.getRegisteredFontNames():
            pdfmetrics.registerFont(TTFont(name, str(directory / filename)))
    pdfmetrics.registerFontFamily(names[0], normal=names[0], bold=names[1], italic=names[0], boldItalic=names[1])
    return names
