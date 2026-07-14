"""Command-line interface for builds, plans, explanations, watches, and cache cleanup."""

from __future__ import annotations

import argparse
import os
import stat
import sys
from pathlib import Path

from pyinc import PyIncError, ReconcileResult

from . import __version__
from .analysis import collect_compiler_warnings, linked_module_model, module_record
from .cache import CacheSession, clean_cache, ledger_directory, open_cache, save_cache
from .errors import PyincDocsError
from .site import reconcile_site
from .watch import watch_loop


def _absolute(path: str) -> str:
    try:
        return os.path.abspath(os.path.expanduser(path))
    except (OSError, TypeError, ValueError) as error:
        raise PyincDocsError(f"invalid filesystem path {path!r}: {error}") from error


def _path_kind(path: str) -> str:
    try:
        metadata = os.lstat(path)
    except FileNotFoundError:
        return "missing"
    except OSError as error:
        raise PyincDocsError(f"cannot inspect path {path}: {error}") from error
    if stat.S_ISLNK(metadata.st_mode):
        return "symlink"
    if stat.S_ISDIR(metadata.st_mode):
        return "directory"
    if stat.S_ISREG(metadata.st_mode):
        return "file"
    return "other"


def _validate_source(source: str) -> None:
    kind = _path_kind(source)
    if kind == "missing":
        raise PyincDocsError(f"source package does not exist: {source}")
    if kind == "symlink":
        raise PyincDocsError(f"source package may not be a symbolic link: {source}")
    if kind != "directory":
        raise PyincDocsError(f"source package is not a regular directory: {source}")
    init = os.path.join(source, "__init__.py")
    if _path_kind(init) != "file":
        raise PyincDocsError(f"source package requires a regular __init__.py: {init}")


def _validate_optional_directory(path: str, label: str) -> None:
    kind = _path_kind(path)
    if kind not in {"missing", "directory"}:
        raise PyincDocsError(f"{label} must be a regular directory or absent: {path}")


def _overlap(left: str, right: str) -> bool:
    left_real = os.path.realpath(left)
    right_real = os.path.realpath(right)
    try:
        common = os.path.commonpath((left_real, right_real))
    except ValueError:
        return False
    return common in {left_real, right_real}


def _validate_roots(source: str, output: str | None, state: str) -> None:
    _validate_source(source)
    _validate_optional_directory(state, "state directory")
    if output is not None:
        _validate_optional_directory(output, "output directory")
        if _overlap(source, output):
            raise PyincDocsError("source and output directories may not overlap")
        if _overlap(output, state):
            raise PyincDocsError("output and state directories may not overlap")
    if _overlap(source, state):
        raise PyincDocsError("source and state directories may not overlap")


def _title(source: str, requested: str | None) -> str:
    if requested is not None:
        if not requested.strip():
            raise PyincDocsError("--title may not be empty")
        return requested
    return f"{Path(source).name} API"


def _print_warnings(session: CacheSession, compiler: tuple[str, ...] = ()) -> None:
    for warning in tuple(session.warnings) + tuple(compiler):
        print(f"warning: {warning}", file=sys.stderr)
    session.warnings.clear()


def _print_result(result: ReconcileResult) -> None:
    for label in ("created", "updated", "repaired", "deleted", "unchanged"):
        paths = getattr(result, label)
        value = ", ".join(paths) if paths else "-"
        print(f"{label}: {value}")
    if result.dry_run:
        print("mode: plan")


def _print_statistics(session: CacheSession) -> None:
    stats = session.db.statistics()
    print(
        "queries: "
        f"executed={stats.query_executions} "
        f"backdated={stats.query_backdates} "
        f"reused={stats.query_reuses}"
    )
    print(f"resources: loaded={stats.resource_loads} probe_hits={stats.resource_probe_hits}")


def _run_reconcile(args: argparse.Namespace, *, dry_run: bool) -> int:
    source = _absolute(args.source)
    output = _absolute(args.output)
    state = _absolute(args.state_dir)
    _validate_roots(source, output, state)
    session = open_cache(source, _title(source, args.title), state)
    warnings = collect_compiler_warnings(session.db, source)
    ledger = ledger_directory(session, output)
    result = reconcile_site(
        session.db,
        source,
        output_root=output,
        ledger_dir=ledger,
        dry_run=dry_run,
    )
    save_cache(session)
    _print_warnings(session, warnings)
    _print_result(result)
    if args.stats:
        _print_statistics(session)
    return 0


def _run_explain(args: argparse.Namespace) -> int:
    source = _absolute(args.source)
    state = _absolute(args.state_dir)
    _validate_roots(source, None, state)
    session = open_cache(source, _title(source, args.title), state)
    module_record(session.db, source, args.module)
    linked_module_model(session.db, source, args.module)
    warnings = collect_compiler_warnings(session.db, source)
    explanation = session.db.explain(linked_module_model, source, args.module)
    save_cache(session)
    _print_warnings(session, warnings)
    print(explanation)
    return 0


def _run_watch(args: argparse.Namespace) -> int:
    source = _absolute(args.source)
    output = _absolute(args.output)
    state = _absolute(args.state_dir)
    _validate_roots(source, output, state)
    if args.interval_ms <= 0:
        raise PyincDocsError("--interval-ms must be greater than zero")
    if args.debounce_ms < 0:
        raise PyincDocsError("--debounce-ms may not be negative")
    session = open_cache(source, _title(source, args.title), state)

    def success(result: ReconcileResult, warnings: tuple[str, ...]) -> None:
        _print_warnings(session, warnings)
        _print_result(result)
        if args.stats:
            _print_statistics(session)

    def failure(error: BaseException) -> None:
        _print_warnings(session)
        print(f"error: {error}", file=sys.stderr)

    print(f"watching: {source}")
    try:
        watch_loop(
            session,
            source,
            output,
            interval_ms=args.interval_ms,
            debounce_ms=args.debounce_ms,
            on_success=success,
            on_error=failure,
        )
    except KeyboardInterrupt:
        print("watch stopped")
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="pyinc-docs")
    parser.add_argument("--version", action="version", version=f"pyinc-docs {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)

    def add_build_options(command: argparse.ArgumentParser, *, watch: bool = False) -> None:
        command.add_argument("source", metavar="SOURCE")
        command.add_argument("-o", "--output", default="site")
        command.add_argument("--state-dir", default=".pyinc-docs")
        command.add_argument("--title")
        if watch:
            command.add_argument("--interval-ms", type=int, default=250)
            command.add_argument("--debounce-ms", type=int, default=150)
        command.add_argument("--stats", action="store_true")

    build = commands.add_parser("build", help="compile and reconcile a documentation site")
    add_build_options(build)
    plan = commands.add_parser("plan", help="validate and preview reconciliation")
    add_build_options(plan)
    watch = commands.add_parser("watch", help="rebuild after settled source changes")
    add_build_options(watch, watch=True)

    explain = commands.add_parser("explain", help="explain one linked module query")
    explain.add_argument("source", metavar="SOURCE")
    explain.add_argument("module", metavar="MODULE")
    explain.add_argument("--state-dir", default=".pyinc-docs")
    explain.add_argument("--title")

    cache = commands.add_parser("cache", help="manage durable compiler state")
    cache_commands = cache.add_subparsers(dest="cache_command", required=True)
    clean = cache_commands.add_parser("clean", help="remove validated pyinc-docs state")
    clean.add_argument("--state-dir", default=".pyinc-docs")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "build":
            return _run_reconcile(args, dry_run=False)
        if args.command == "plan":
            return _run_reconcile(args, dry_run=True)
        if args.command == "watch":
            return _run_watch(args)
        if args.command == "explain":
            return _run_explain(args)
        if args.command == "cache" and args.cache_command == "clean":
            clean_cache(_absolute(args.state_dir))
            print("cache cleaned")
            return 0
    except (OSError, PyIncError, PyincDocsError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 2


__all__ = ["main"]
