"""Durable checkpoint generations and cache-state safety."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import secrets
import shutil
import stat
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pyinc import ArtifactStore, CheckpointError, Database, FileSystemArtifactStore

from .analysis import PROJECT_CONFIG
from .errors import CacheError
from .site import output_root_identity

_MARKER_NAME = ".pyinc-docs-state.json"
_ACTIVE_NAME = "active.json"
_MARKER = {"schema_version": 1, "tool": "pyinc-docs"}


@dataclass
class CacheSession:
    db: Database
    store: ArtifactStore
    state_dir: Path
    generation: str
    warnings: list[str] = field(default_factory=list)
    loaded_checkpoint: str | None = None


class _ValidatingStore:
    def __init__(self, store: FileSystemArtifactStore) -> None:
        self.store = store
        self.damaged = False

    def get(self, digest: str) -> bytes | None:
        payload = self.store.get(digest)
        if payload is None:
            self.damaged = True
            return None
        expected = digest[2:] if digest.startswith("ck") else digest
        if hashlib.sha256(payload).hexdigest() != expected:
            self.damaged = True
            return None
        return payload

    def put(self, digest: str, payload: bytes) -> None:
        self.store.put(digest, payload)

    def contains(self, digest: str) -> bool:
        return self.get(digest) is not None


def _lstat_kind(path: Path) -> str:
    try:
        metadata = path.lstat()
    except FileNotFoundError:
        return "missing"
    if stat.S_ISLNK(metadata.st_mode):
        return "symlink"
    if stat.S_ISDIR(metadata.st_mode):
        return "directory"
    if stat.S_ISREG(metadata.st_mode):
        return "file"
    return "other"


def _read_json_file(path: Path) -> Any:
    kind = _lstat_kind(path)
    if kind == "missing":
        raise FileNotFoundError(path)
    if kind != "file":
        raise CacheError(f"cache metadata is not a regular file: {path}")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError, RecursionError) as error:
        raise CacheError(f"cannot read cache metadata {path}: {error}") from error


def _atomic_json(path: Path, payload: dict[str, object]) -> None:
    data = json.dumps(payload, ensure_ascii=True, sort_keys=True, separators=(",", ":")) + "\n"
    descriptor, temporary = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temporary)
        raise


def _validate_state_directory(path: Path, *, create: bool) -> None:
    kind = _lstat_kind(path)
    if kind == "missing":
        if not create:
            raise CacheError(f"cache state does not exist: {path}")
        try:
            path.mkdir(parents=True)
        except OSError as error:
            raise CacheError(f"cannot create cache state {path}: {error}") from error
        kind = _lstat_kind(path)
    if kind != "directory":
        raise CacheError(f"cache state is not a regular directory: {path}")

    marker = path / _MARKER_NAME
    marker_kind = _lstat_kind(marker)
    if marker_kind == "missing":
        if not create:
            raise CacheError(f"cache marker is missing: {marker}")
        try:
            existing = tuple(path.iterdir())
        except OSError as error:
            raise CacheError(f"cannot inspect cache state {path}: {error}") from error
        if existing:
            raise CacheError(f"refusing to initialize non-empty unmarked cache directory: {path}")
        _atomic_json(marker, _MARKER)
        return
    if marker_kind != "file":
        raise CacheError(f"cache marker is not a regular file: {marker}")
    marker_payload = _read_json_file(marker)
    if marker_payload != _MARKER:
        raise CacheError(f"cache marker does not identify pyinc-docs state: {marker}")


def _valid_generation(value: object) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 32
        and all(character in "0123456789abcdef" for character in value)
    )


def _valid_checkpoint(value: object) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 66
        and value.startswith("ck")
        and all(character in "0123456789abcdef" for character in value[2:])
    )


def _new_generation(state: Path, source: str, title: str, warnings: list[str]) -> CacheSession:
    generations = state / "generations"
    generations.mkdir(exist_ok=True)
    if _lstat_kind(generations) != "directory":
        raise CacheError(f"cache generations path is unsafe: {generations}")
    while True:
        generation = secrets.token_hex(16)
        root = generations / generation
        try:
            root.mkdir()
            break
        except FileExistsError:
            continue
        except OSError as error:
            raise CacheError(f"cannot create cache generation {root}: {error}") from error
    store = _ValidatingStore(FileSystemArtifactStore(root))
    db = Database(mode="strict")
    db.set(PROJECT_CONFIG, (source, title))
    return CacheSession(
        db=db, store=store, state_dir=state, generation=generation, warnings=warnings
    )


def open_cache(source: str, title: str, state_dir: str) -> CacheSession:
    state = Path(state_dir)
    _validate_state_directory(state, create=True)
    warnings: list[str] = []
    active = state / _ACTIVE_NAME
    active_kind = _lstat_kind(active)
    if active_kind == "missing":
        warnings.append("cache pointer is missing; starting a fresh generation")
        return _new_generation(state, source, title, warnings)
    if active_kind != "file":
        raise CacheError(f"cache pointer is not a regular file: {active}")

    try:
        payload = _read_json_file(active)
    except CacheError as error:
        warnings.append(f"{error}; starting a fresh generation")
        return _new_generation(state, source, title, warnings)
    if (
        not isinstance(payload, dict)
        or set(payload) != {"checkpoint", "generation", "schema_version"}
        or payload.get("schema_version") != 1
        or not _valid_generation(payload.get("generation"))
        or not _valid_checkpoint(payload.get("checkpoint"))
    ):
        warnings.append("cache pointer is corrupt; starting a fresh generation")
        return _new_generation(state, source, title, warnings)

    generation = payload["generation"]
    checkpoint = payload["checkpoint"]
    assert isinstance(generation, str) and isinstance(checkpoint, str)
    root = state / "generations" / generation
    if _lstat_kind(root) != "directory":
        warnings.append("active cache generation is missing; starting a fresh generation")
        return _new_generation(state, source, title, warnings)

    try:
        store = _ValidatingStore(FileSystemArtifactStore(root))
        db = Database(mode="strict")
        db.set(PROJECT_CONFIG, (source, title))
        db.load_checkpoint(checkpoint, store=store)
        if store.damaged:
            raise CacheError("active checkpoint references missing or corrupt data")
    except (CacheError, CheckpointError, KeyError, OSError, ValueError) as error:
        warnings.append(f"cannot load active checkpoint ({error}); starting a fresh generation")
        return _new_generation(state, source, title, warnings)
    return CacheSession(
        db=db,
        store=store,
        state_dir=state,
        generation=generation,
        warnings=warnings,
        loaded_checkpoint=checkpoint,
    )


def save_cache(session: CacheSession) -> str | None:
    """Save and activate a checkpoint, returning None when cache publication fails."""
    try:
        checkpoint = session.db.save_checkpoint(store=session.store)
        _atomic_json(
            session.state_dir / _ACTIVE_NAME,
            {
                "checkpoint": checkpoint,
                "generation": session.generation,
                "schema_version": 1,
            },
        )
    except (CheckpointError, OSError, ValueError) as error:
        session.warnings.append(f"cannot save cache checkpoint: {error}")
        return None
    session.loaded_checkpoint = checkpoint
    return checkpoint


def ledger_directory(session: CacheSession, output_root: str) -> str:
    actions = session.state_dir / "actions"
    try:
        actions.mkdir(exist_ok=True)
    except OSError as error:
        raise CacheError(f"cannot create action-state directory {actions}: {error}") from error
    if _lstat_kind(actions) != "directory":
        raise CacheError(f"action-state directory is unsafe: {actions}")
    ledger = actions / output_root_identity(output_root)
    try:
        ledger.mkdir(exist_ok=True)
    except OSError as error:
        raise CacheError(f"cannot create output action ledger {ledger}: {error}") from error
    if _lstat_kind(ledger) != "directory":
        raise CacheError(f"output action ledger is unsafe: {ledger}")
    return os.fspath(ledger)


def _validate_tree_no_links(path: Path) -> None:
    if _lstat_kind(path) != "directory":
        raise CacheError(f"cache path is not a regular directory: {path}")
    with os.scandir(path) as iterator:
        for entry in iterator:
            child = path / entry.name
            if entry.is_symlink():
                raise CacheError(f"cache cleanup refuses symbolic link: {child}")
            if entry.is_dir(follow_symlinks=False):
                _validate_tree_no_links(child)
            elif not entry.is_file(follow_symlinks=False):
                raise CacheError(f"cache cleanup refuses special file: {child}")


def clean_cache(state_dir: str) -> None:
    state = Path(state_dir)
    _validate_state_directory(state, create=False)
    resolved = state.resolve(strict=True)
    suspicious = {Path(resolved.anchor), Path.home().resolve(), Path.cwd().resolve()}
    if resolved in suspicious:
        raise CacheError(f"refusing to clean suspicious cache target: {resolved}")

    allowed = {_MARKER_NAME, _ACTIVE_NAME, "generations", "actions"}
    names = {entry.name for entry in state.iterdir()}
    unknown = sorted(names - allowed)
    if unknown:
        raise CacheError(
            f"refusing to clean cache directory with unknown entries: {', '.join(unknown)}"
        )
    for directory_name in ("generations", "actions"):
        directory = state / directory_name
        if _lstat_kind(directory) == "missing":
            continue
        _validate_tree_no_links(directory)
    active = state / _ACTIVE_NAME
    if _lstat_kind(active) not in {"missing", "file"}:
        raise CacheError(f"cache cleanup refuses unsafe pointer: {active}")
    marker = state / _MARKER_NAME
    if _lstat_kind(marker) != "file":
        raise CacheError(f"cache cleanup refuses unsafe marker: {marker}")
    try:
        shutil.rmtree(state)
    except OSError as error:
        raise CacheError(f"cannot remove cache state {state}: {error}") from error


__all__ = [
    "CacheSession",
    "clean_cache",
    "ledger_directory",
    "open_cache",
    "save_cache",
]
