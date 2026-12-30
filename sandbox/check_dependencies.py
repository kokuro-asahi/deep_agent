"""Smoke-test the sandbox image after installing sandbox/requirements.txt."""

from importlib import import_module
from shutil import which


def main():
    failures = []
    for module in ("lzma", "pypdf", "openpyxl", "defusedxml", "xlrd", "reportlab.pdfbase.ttfonts",
                   "PIL.Image", "pdfrw", "docx", "markdown_it", "pptx", "pydantic", "httpx", "playwright.sync_api"):
        try:
            import_module(module)
        except (ImportError, OSError) as exc:
            failures.append(f"{module}: {exc}")
    for command in ("libreoffice", "ffmpeg"):
        print(f"{command}: {which(command) or 'optional, unavailable'}")
    if failures:
        raise SystemExit("\n".join(failures))
    print("Sandbox imports OK")


if __name__ == "__main__":
    main()
