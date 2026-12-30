"""Executed inside the sandbox. Allocate an immutable, session-local input directory."""

import hashlib
import json
from pathlib import Path
import shutil
import sys


def create_alias(files):
    parent = Path("/workspace/inputs")
    if parent.resolve() != parent:
        raise ValueError("Invalid inputs directory")
    parent.mkdir(exist_ok=True)
    index = 1 + max((int(p.name) for p in parent.iterdir()
                     if p.name.isdecimal() and len(p.name) <= 9), default=0)
    directory = parent / f"{index:02d}"
    directory.mkdir()
    for source, metadata in files.items():
        path = Path(source)
        if path.resolve() != path or not path.is_relative_to("/workspace/parsed"):
            raise ValueError("Invalid parsed source")
        target = directory / path.name
        with path.open("rb") as src, target.open("xb") as dst:
            shutil.copyfileobj(src, dst)
        if hashlib.sha256(target.read_bytes()).hexdigest() != metadata["sha256"]:
            raise ValueError("Input copy verification failed")
    return directory.name


if __name__ == "__main__":
    print(create_alias(json.loads(sys.argv[1])))
