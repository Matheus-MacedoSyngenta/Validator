"""Local and upload sources. Archive names are metadata, never destination paths."""

import os
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import BinaryIO, Protocol
from zipfile import ZipFile


class SourceReadError(ValueError):
    """An actionable import error safe to show without source credentials."""


@dataclass
class SourceFile:
    name: str
    location: str
    stream: BinaryIO
    expected_size: int | None = None


class Source(Protocol):
    def files(self) -> Iterator[SourceFile]: ...


def read_file(path: Path) -> Iterator[SourceFile]:
    with path.open("rb") as stream:
        yield SourceFile(path.name, str(path.resolve()), stream)


def raise_walk_error(error: OSError) -> None:
    raise error


@dataclass
class LocalFolderSource:
    path: Path
    recursive: bool = True
    exclude: Path | None = None

    def files(self) -> Iterator[SourceFile]:
        root = Path(self.path).resolve(strict=True)
        if not root.is_dir():
            raise NotADirectoryError(root)
        excluded = self.exclude.resolve() if self.exclude else None
        for directory, folders, names in os.walk(root, onerror=raise_walk_error):
            base = Path(directory)
            folders[:] = sorted(
                name for name in folders if self.recursive and (base / name).resolve() != excluded
            )
            for name in sorted(names):
                yield from read_file(base / name)


class UploadSource:
    def __init__(self, files: Path | Iterable[Path]) -> None:
        self.paths = [files] if isinstance(files, Path) else list(files)

    def files(self) -> Iterator[SourceFile]:
        for path in self.paths:
            if path.suffix.lower() != ".zip":
                yield from read_file(path)
                continue
            with ZipFile(path) as archive:
                for member in archive.infolist():
                    if member.is_dir():
                        continue
                    name = PurePosixPath(member.filename.replace("\\", "/")).name
                    location = f"{path.resolve()}!/{member.filename}"
                    with archive.open(member) as stream:
                        yield SourceFile(name, location, stream)
