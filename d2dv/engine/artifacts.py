"""Atomically publish a validated JSON artifact on the destination filesystem."""

import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile

from pydantic import BaseModel


def write_json(path: Path, model: BaseModel) -> Path:
    return write_bytes(path, model.model_dump_json().encode("utf-8"))


@contextmanager
def staged_file(path: Path) -> Iterator[Path]:
    """Stage beside the destination so Windows inherits the destination directory ACL."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, suffix=path.suffix, delete=False) as temp:
        temporary = Path(temp.name)
    try:
        yield temporary
    finally:
        temporary.unlink(missing_ok=True)


def write_bytes(path: Path, data: bytes) -> Path:
    with staged_file(path) as temporary:
        temporary.write_bytes(data)
        os.replace(temporary, path)
    return path
