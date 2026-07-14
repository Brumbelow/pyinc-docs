"""Application-owned tracked resources."""

from __future__ import annotations

import os
import stat
from dataclasses import dataclass
from typing import TypeAlias

from pyinc import BinaryFileResource, Database, Resource

from .models import DirectoryPayload

SourceFileProbe: TypeAlias = tuple[str, str] | tuple[str]
MISSING_SOURCE_BYTES = b"\0pyinc-docs:missing-source\0"
_BINARY_FILES = BinaryFileResource()


def _directory_snapshot(path: str) -> DirectoryPayload:
    try:
        metadata = os.lstat(path)
    except FileNotFoundError:
        return ("missing", ())
    if stat.S_ISLNK(metadata.st_mode):
        return ("symlink", ())
    if not stat.S_ISDIR(metadata.st_mode):
        if stat.S_ISREG(metadata.st_mode):
            return ("file", ())
        return ("other", ())

    entries: list[tuple[str, str]] = []
    try:
        with os.scandir(path) as iterator:
            for entry in iterator:
                if entry.is_symlink():
                    kind = "symlink"
                elif entry.is_file(follow_symlinks=False):
                    kind = "file"
                elif entry.is_dir(follow_symlinks=False):
                    kind = "directory"
                else:
                    kind = "other"
                entries.append((entry.name, kind))
    except FileNotFoundError:
        return ("missing", ())
    return ("directory", tuple(sorted(entries)))


@dataclass(frozen=True)
class DirectoryEntriesResource(Resource[str, DirectoryPayload, DirectoryPayload]):
    """Report directory entry names and types without following links."""

    def label(self, path: str) -> str:
        return f"pyinc-docs-directory[{path}]"

    def identity(self) -> tuple[str]:
        return ("pyinc-docs/directory-entries-v1",)

    def probe(self, path: str) -> DirectoryPayload:
        return _directory_snapshot(path)

    def load(self, db: Database, path: str) -> DirectoryPayload:
        return _directory_snapshot(path)

    def probe_and_load(self, db: Database, path: str) -> tuple[DirectoryPayload, DirectoryPayload]:
        snapshot = _directory_snapshot(path)
        return snapshot, snapshot


@dataclass(frozen=True)
class SourceBinaryFileResource(Resource[str | os.PathLike[str], bytes, SourceFileProbe]):
    """Binary source reads that make a removed file a tracked value."""

    def identity(self) -> tuple[str]:
        return ("pyinc-docs/source-binary-file-v1",)

    def label(self, path: str | os.PathLike[str]) -> str:
        return _BINARY_FILES.label(path)

    def probe(self, path: str | os.PathLike[str]) -> SourceFileProbe:
        return _BINARY_FILES.probe(path)

    def load(self, db: Database, path: str | os.PathLike[str]) -> bytes:
        try:
            return _BINARY_FILES.load(db, path)
        except FileNotFoundError:
            return MISSING_SOURCE_BYTES

    def probe_and_load(
        self, db: Database, path: str | os.PathLike[str]
    ) -> tuple[SourceFileProbe, bytes]:
        try:
            return _BINARY_FILES.probe_and_load(db, path)
        except FileNotFoundError:
            return ("missing",), MISSING_SOURCE_BYTES


__all__ = ["DirectoryEntriesResource"]
