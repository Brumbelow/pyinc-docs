"""Desired site outputs and declared-output reconciliation."""

from __future__ import annotations

import hashlib
import json
import os
import stat
from pathlib import Path

from pyinc import Database, Output, ReconcileResult, action, query

from .analysis import workspace_layout
from .errors import CompilationError
from .models import OutputPayload
from .render import render_index, render_module, render_search, render_style, render_symbols_json

_TOOL = "pyinc-docs/site-v1"
_MANIFEST_NAME = f".pyinc-action.{hashlib.sha256(_TOOL.encode()).hexdigest()}.json"


@query(key="pyinc-docs:site-outputs-v1")
def site_outputs(db: Database, source: str) -> tuple[OutputPayload, ...]:
    return collect_site_outputs(db, source)


def collect_site_outputs(db: Database, source: str) -> tuple[OutputPayload, ...]:
    """Drive each rendered root directly so every module can warm independently."""
    modules, _warnings = workspace_layout(db, source)
    outputs: list[OutputPayload] = [
        ("index.html", render_index(db, source)),
        ("symbols.json", render_symbols_json(db, source)),
        ("assets/style.css", render_style(db)),
        ("assets/search.js", render_search(db)),
    ]
    outputs.extend(
        (f"modules/{module}.html", render_module(db, source, module))
        for module, _path, _is_package in modules
    )
    return tuple(sorted(outputs))


@action(tool=_TOOL)
def reconcile_outputs(
    db: Database,
    desired: tuple[OutputPayload, ...],
    adopted: tuple[OutputPayload, ...] = (),
) -> tuple[Output, ...]:
    del db
    desired_paths = {path for path, _content in desired}
    combined = desired + tuple(item for item in adopted if item[0] not in desired_paths)
    return tuple(Output(path, content) for path, content in combined)


def _regular_bytes(root: Path, relative: str) -> bytes | None:
    try:
        root_metadata = root.lstat()
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(root_metadata.st_mode) or not stat.S_ISDIR(root_metadata.st_mode):
        raise CompilationError(f"generated output root is not a regular directory: {root}")

    parts = relative.split("/")
    parent = root
    for part in parts[:-1]:
        parent /= part
        try:
            parent_metadata = parent.lstat()
        except FileNotFoundError:
            return None
        if stat.S_ISLNK(parent_metadata.st_mode) or not stat.S_ISDIR(parent_metadata.st_mode):
            raise CompilationError(f"prior generated output parent is unsafe: {parent}")

    path = parent / parts[-1]
    try:
        metadata = path.lstat()
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISREG(metadata.st_mode):
        raise CompilationError(f"prior generated output is not a regular file: {relative}")
    return path.read_bytes()


def _prior_generated_outputs(root: Path) -> tuple[OutputPayload, ...]:
    raw = _regular_bytes(root, "symbols.json")
    if raw is None:
        return ()
    try:
        payload = json.loads(raw)
    except (UnicodeDecodeError, ValueError, RecursionError):
        return ()
    if (
        not isinstance(payload, dict)
        or payload.get("generator") != "pyinc-docs"
        or payload.get("schema_version") != 1
        or not isinstance(payload.get("symbols"), list)
    ):
        return ()

    paths = {"index.html", "symbols.json", "assets/style.css", "assets/search.js"}
    for record in payload["symbols"]:
        if not isinstance(record, dict) or record.get("kind") != "module":
            continue
        module = record.get("module")
        if not isinstance(module, str) or not all(
            part.isascii() and part.isidentifier() for part in module.split(".")
        ):
            continue
        paths.add(f"modules/{module}.html")

    outputs: list[OutputPayload] = []
    for relative in sorted(paths):
        content = _regular_bytes(root, relative)
        if content is not None:
            outputs.append((relative, content))
    return tuple(outputs)


def _ledger_exists(ledger_dir: Path) -> bool:
    path = ledger_dir / _MANIFEST_NAME
    try:
        metadata = path.lstat()
    except FileNotFoundError:
        return False
    if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISREG(metadata.st_mode):
        raise CompilationError(f"action ledger is not a regular file: {path}")
    return True


def reconcile_site(
    db: Database,
    source: str,
    *,
    output_root: str,
    ledger_dir: str,
    dry_run: bool,
) -> ReconcileResult:
    """Reconcile or plan, reconstructing ownership from a prior public index."""
    root = Path(output_root)
    ledger = Path(ledger_dir)
    desired = collect_site_outputs(db, source)
    desired_paths = {path for path, _content in desired}
    adopted = () if _ledger_exists(ledger) else _prior_generated_outputs(root)
    stale = tuple(item for item in adopted if item[0] not in desired_paths)

    if dry_run:
        if stale:
            reconcile_outputs.plan(
                db,
                desired,
                adopted,
                root=output_root,
                state_dir=ledger_dir,
            )
        planned = reconcile_outputs.plan(
            db,
            desired,
            root=output_root,
            state_dir=ledger_dir,
        )
        return ReconcileResult(
            created=planned.created,
            updated=planned.updated,
            repaired=planned.repaired,
            deleted=tuple(sorted(path for path, _content in stale)),
            unchanged=planned.unchanged,
            dry_run=True,
        )

    if not stale:
        return reconcile_outputs.reconcile(
            db,
            desired,
            root=output_root,
            state_dir=ledger_dir,
        )

    adopted_result = reconcile_outputs.reconcile(
        db,
        desired,
        adopted,
        root=output_root,
        state_dir=ledger_dir,
    )
    final = reconcile_outputs.reconcile(
        db,
        desired,
        root=output_root,
        state_dir=ledger_dir,
    )
    return ReconcileResult(
        created=tuple(path for path in adopted_result.created if path in desired_paths),
        updated=tuple(path for path in adopted_result.updated if path in desired_paths),
        repaired=tuple(path for path in adopted_result.repaired if path in desired_paths),
        deleted=final.deleted,
        unchanged=tuple(path for path in adopted_result.unchanged if path in desired_paths),
        dry_run=False,
    )


def output_root_identity(path: str) -> str:
    resolved = os.path.normcase(os.path.realpath(path))
    return hashlib.sha256(os.fsencode(resolved)).hexdigest()


__all__ = [
    "output_root_identity",
    "collect_site_outputs",
    "reconcile_outputs",
    "reconcile_site",
    "site_outputs",
]
