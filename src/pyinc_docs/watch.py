"""Portable SHA-256 polling and debounce outside the query graph."""

from __future__ import annotations

import hashlib
import os
import stat
import time
from collections.abc import Callable
from pathlib import Path

from pyinc import PyIncError, ReconcileResult

from .analysis import collect_compiler_warnings
from .cache import CacheSession, ledger_directory, save_cache
from .errors import CompilationError, PyincDocsError
from .site import reconcile_site

PollState = tuple[tuple[str, str, str], ...]


def source_poll_state(source: str) -> PollState:
    """Hash Python bytes and all entry identities without following links."""
    root = Path(source)
    records: list[tuple[str, str, str]] = []

    def walk(path: Path, relative: str) -> None:
        try:
            metadata = path.lstat()
        except FileNotFoundError as error:
            raise CompilationError(f"watched source path is missing: {path}") from error
        if stat.S_ISLNK(metadata.st_mode):
            raise CompilationError(f"watched source path is a symbolic link: {path}")
        if not stat.S_ISDIR(metadata.st_mode):
            raise CompilationError(f"watched source path is not a directory: {path}")
        with os.scandir(path) as iterator:
            entries = sorted(iterator, key=lambda item: item.name)
        for entry in entries:
            child_relative = f"{relative}/{entry.name}" if relative else entry.name
            if entry.is_symlink():
                raise CompilationError(f"watched source contains a symbolic link: {child_relative}")
            if entry.is_dir(follow_symlinks=False):
                if entry.name == "__pycache__":
                    continue
                records.append((child_relative, "directory", ""))
                walk(Path(entry.path), child_relative)
            elif entry.is_file(follow_symlinks=False):
                digest = ""
                if entry.name.endswith(".py"):
                    digest = hashlib.sha256(Path(entry.path).read_bytes()).hexdigest()
                records.append((child_relative, "file", digest))
            else:
                records.append((child_relative, "other", ""))

    walk(root, "")
    return tuple(records)


def _safe_poll_state(source: str) -> PollState:
    try:
        return source_poll_state(source)
    except (OSError, PyincDocsError) as error:
        digest = hashlib.sha256(str(error).encode("utf-8", "backslashreplace")).hexdigest()
        return (("<poll-error>", type(error).__name__, digest),)


def _compile(
    session: CacheSession,
    source: str,
    output_root: str,
) -> tuple[ReconcileResult, tuple[str, ...]]:
    warnings = collect_compiler_warnings(session.db, source)
    ledger = ledger_directory(session, output_root)
    result = reconcile_site(
        session.db,
        source,
        output_root=output_root,
        ledger_dir=ledger,
        dry_run=False,
    )
    save_cache(session)
    return result, warnings


def watch_loop(
    session: CacheSession,
    source: str,
    output_root: str,
    *,
    interval_ms: int,
    debounce_ms: int,
    on_success: Callable[[ReconcileResult, tuple[str, ...]], None],
    on_error: Callable[[BaseException], None],
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    max_cycles: int | None = None,
) -> None:
    """Build immediately, then reconcile each settled source change."""
    try:
        result, warnings = _compile(session, source, output_root)
    except (OSError, PyIncError, PyincDocsError, ValueError) as error:
        on_error(error)
    else:
        on_success(result, warnings)

    previous = _safe_poll_state(source)
    deadline: float | None = None
    cycles = 0
    while max_cycles is None or cycles < max_cycles:
        sleep(interval_ms / 1000)
        cycles += 1
        current = _safe_poll_state(source)
        now = clock()
        if current != previous:
            previous = current
            deadline = now + debounce_ms / 1000
        if deadline is None or now < deadline:
            continue
        deadline = None
        try:
            result, warnings = _compile(session, source, output_root)
        except (OSError, PyIncError, PyincDocsError, ValueError) as error:
            on_error(error)
        else:
            on_success(result, warnings)


__all__ = ["source_poll_state", "watch_loop"]
