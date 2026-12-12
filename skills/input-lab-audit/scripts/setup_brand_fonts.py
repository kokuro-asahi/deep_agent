#!/usr/bin/env python3
"""Download the optional report fonts directly from their publishers."""

import argparse
import hashlib
from io import BytesIO
from pathlib import Path, PurePosixPath
from tempfile import NamedTemporaryFile
from urllib.request import Request, urlopen
from zipfile import BadZipFile, ZipFile


FONTS = (
    (
        "DingTalk JinBuTi.ttf",
        "https://files.alicdn.com/tpsservice/d2e8c2b4caac7b58925cd02186fca2a9.zip",
        "https://page.dingtalk.com/",
        "6f6a1e15f33d559ff3d0d7dcc8bd9ab25a6dbd8e9bcd29865daf7615a17ea284",
    ),
    (
        "AlibabaPuHuiTi-3-85-Bold.ttf",
        "https://fonts.alibabadesign.com/AlibabaPuHuiTi-3/AlibabaPuHuiTi-3-85-Bold/"
        "AlibabaPuHuiTi-3-85-Bold.ttf",
        "https://fonts.alibabagroup.com/",
        "d50f483fd8d9f95f9edbecdc199aee5fa9ddc5db8027f0d80334c3f502af61c8",
    ),
)


def font_bytes(name, url, referer):
    request = Request(url, headers={"Referer": referer})
    with urlopen(request, timeout=30) as response:
        content = response.read(32 * 1024 * 1024 + 1)
    if len(content) > 32 * 1024 * 1024:
        raise ValueError("官方资源超过预期大小")
    if not url.endswith(".zip"):
        return content
    with ZipFile(BytesIO(content)) as archive:
        for item in archive.infolist():
            if PurePosixPath(item.filename).name == name and item.file_size <= 16 * 1024 * 1024:
                return archive.read(item)
    raise ValueError(f"官方 ZIP 内未找到 {name}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, default=Path.home() / ".codex" / "fonts")
    folder = parser.parse_args().directory.expanduser().resolve()
    for name, url, referer, expected in FONTS:
        path = folder / name
        if path.is_file():
            print(f"已使用本地字体：{path}")
            continue
        try:
            content = font_bytes(name, url, referer)
            if hashlib.sha256(content).hexdigest() != expected:
                raise ValueError("官方文件与已核验版本不同。请在官网确认新版本并手动安装。")
            folder.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile(dir=folder, delete=False) as stream:
                stage = Path(stream.name)
            try:
                stage.write_bytes(content)
                stage.replace(path)
            finally:
                stage.unlink(missing_ok=True)
        except (OSError, ValueError, BadZipFile) as error:
            raise SystemExit(f"{name} 获取失败：{error}") from error
        print(f"已保存官方字体：{path}")


if __name__ == "__main__":
    main()
