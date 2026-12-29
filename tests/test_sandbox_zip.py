import subprocess
from types import SimpleNamespace

import pytest

from app.errors import AppError
from app.sandbox.provider import TencentProvider, _skill_archive


@pytest.mark.parametrize("mode", ["multiple", "empty", "corrupt"])
def test_initialize_skill_zip(tmp_path, mode):
    provider = TencentProvider(None)
    files = [] if mode == "empty" else [
        ("/skills/one/SKILL.md", b"one"),
        ("/skills/one/scripts/run.py", b"print(1)"),
        ("/skills/中文/assets/a b.bin", b"\x00\xff"),
    ]
    uploads = []
    commands = []
    skills = tmp_path / "skills"

    def write(path, content, **kwargs):
        assert kwargs["user"] == "root"
        uploads.append(path)
        (tmp_path / path.split("/")[-1]).write_bytes(b"bad" if mode == "corrupt" else content)

    def run(handle, command, **kwargs):
        commands.append(command)
        if command.startswith("mountpoint"):
            return SimpleNamespace(exit_code=0)
        assert kwargs["user"] == "root"
        local = command.replace("/root/", "./").replace(" /skills", " ./skills").replace("&& sync", "&& true")
        result = subprocess.run(["bash", "-c", local], cwd=tmp_path)
        return SimpleNamespace(exit_code=result.returncode)

    provider.run = run
    handle = SimpleNamespace(files=SimpleNamespace(write=write))
    if mode == "corrupt":
        with pytest.raises(AppError):
            provider.initialize(handle, iter(files))
    else:
        provider.initialize(handle, iter(files))
        for path, content in files:
            target = tmp_path / path.lstrip("/")
            assert target.read_bytes() == content
            assert not target.stat().st_mode & 0o222
        assert not skills.stat().st_mode & 0o222
    assert len(commands) == 3
    assert len(uploads) == int(bool(files))
    assert not list(tmp_path.glob("*.zip"))


@pytest.mark.parametrize("path", ["/workspace/a", "/skills/../a", "/skills//a", "/skills/a\\b", "/skills/a\x00b"])
def test_invalid_skill_archive_path(path):
    with pytest.raises(ValueError):
        _skill_archive([(path, b"data")])
