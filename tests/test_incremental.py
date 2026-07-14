from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from pyinc import ReconcileResult

from pyinc_docs.analysis import PROJECT_CONFIG, decoded_source, module_api
from pyinc_docs.cache import CacheSession, ledger_directory, open_cache, save_cache
from pyinc_docs.errors import CompilationError
from pyinc_docs.render import render_module
from pyinc_docs.site import reconcile_site
from pyinc_docs.watch import source_poll_state, watch_loop

TITLE = "Sample API"


def _write_package(source: Path) -> None:
    source.mkdir()
    (source / "__init__.py").write_text(
        '''"""Sample package."""

from .api import Widget, greet

__all__ = ["Widget", "greet"]
''',
        encoding="utf-8",
    )
    (source / "api.py").write_text(
        '''"""Public API."""


class Widget:
    """A documented widget."""

    def __init__(self, name: str) -> None:
        """Create a widget."""
        self.name = name

    def label(self) -> str:
        """Return the display label."""
        return self.name


def greet(name: str) -> str:
    """Return a greeting."""
    return f"Hello {name}"


def _private_helper() -> int:
    return 1
''',
        encoding="utf-8",
    )


@pytest.fixture
def project(tmp_path: Path) -> tuple[Path, Path, Path]:
    source = tmp_path / "samplepkg"
    output = tmp_path / "site"
    state = tmp_path / "state"
    _write_package(source)
    return source, output, state


def _open(source: Path, state: Path, title: str = TITLE) -> CacheSession:
    return open_cache(os.fspath(source), title, os.fspath(state))


def _reconcile(
    session: CacheSession,
    source: Path,
    output: Path,
    *,
    dry_run: bool = False,
) -> ReconcileResult:
    ledger = ledger_directory(session, os.fspath(output))
    return reconcile_site(
        session.db,
        os.fspath(source),
        output_root=os.fspath(output),
        ledger_dir=ledger,
        dry_run=dry_run,
    )


def _tree(root: Path) -> dict[str, bytes]:
    if not root.exists():
        return {}
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def _build(
    source: Path,
    output: Path,
    state: Path,
    *,
    title: str = TITLE,
) -> tuple[CacheSession, ReconcileResult]:
    session = _open(source, state, title)
    result = _reconcile(session, source, output)
    assert save_cache(session) is not None
    return session, result


def _fresh_tree(
    source: Path,
    root: Path,
    *,
    title: str = TITLE,
) -> dict[str, bytes]:
    output = root / "site"
    state = root / "state"
    _build(source, output, state, title=title)
    return _tree(output)


def _expected_paths(*modules: str) -> set[str]:
    return {
        "assets/search.js",
        "assets/style.css",
        "index.html",
        "symbols.json",
        *(f"modules/{module}.html" for module in modules),
    }


def test_cold_build_and_same_process_noop_reuse(
    project: tuple[Path, Path, Path],
) -> None:
    source, output, state = project
    session, cold = _build(source, output, state)
    expected = _expected_paths("samplepkg", "samplepkg.api")

    assert set(cold.created) == expected
    assert not cold.updated
    assert not cold.repaired
    assert not cold.deleted
    assert _tree(output).keys() == expected

    session.db.reset_statistics()
    unchanged = _reconcile(session, source, output)
    statistics = session.db.statistics()

    assert set(unchanged.unchanged) == expected
    assert not unchanged.created
    assert not unchanged.updated
    assert not unchanged.repaired
    assert not unchanged.deleted
    assert statistics.query_executions == 0
    assert statistics.query_backdates == 0
    assert statistics.query_reuses > 0
    assert (
        session.db.inspect(render_module, os.fspath(source), "samplepkg.api").last_decision
        == "reused"
    )


def test_second_process_checkpoint_has_zero_executions_and_backdates(
    project: tuple[Path, Path, Path],
) -> None:
    source, output, state = project
    first, _result = _build(source, output, state)
    checkpoint = first.loaded_checkpoint
    assert checkpoint is not None
    repository = Path(__file__).resolve().parents[1]
    environment = os.environ.copy()
    environment["PYTHONPATH"] = os.pathsep.join(
        filter(None, (os.fspath(repository / "src"), environment.get("PYTHONPATH", "")))
    )
    program = """
import json
import os
import sys

from pyinc_docs.cache import ledger_directory, open_cache
from pyinc_docs.site import reconcile_site

source, output, state, title = sys.argv[1:]
session = open_cache(source, title, state)
session.db.reset_statistics()
result = reconcile_site(
    session.db,
    source,
    output_root=output,
    ledger_dir=ledger_directory(session, output),
    dry_run=False,
)
stats = session.db.statistics()
print(json.dumps({
    "checkpoint": session.loaded_checkpoint,
    "unchanged": result.unchanged,
    "executions": stats.query_executions,
    "backdates": stats.query_backdates,
    "reuses": stats.query_reuses,
}))
"""
    completed = subprocess.run(
        [
            sys.executable,
            "-c",
            program,
            os.fspath(source),
            os.fspath(output),
            os.fspath(state),
            TITLE,
        ],
        cwd=repository,
        env=environment,
        check=True,
        capture_output=True,
        text=True,
    )
    payload = json.loads(completed.stdout)

    assert payload["checkpoint"] == checkpoint
    assert set(payload["unchanged"]) == _expected_paths("samplepkg", "samplepkg.api")
    assert payload["executions"] == 0
    assert payload["backdates"] == 0
    assert payload["reuses"] > 0


def test_concurrent_unchanged_builds_share_state_safely(
    project: tuple[Path, Path, Path],
) -> None:
    source, output, state = project
    _session, _result = _build(source, output, state)
    before = _tree(output)
    repository = Path(__file__).resolve().parents[1]
    environment = os.environ.copy()
    environment["PYTHONPATH"] = os.pathsep.join(
        filter(None, (os.fspath(repository / "src"), environment.get("PYTHONPATH", "")))
    )
    command = [
        sys.executable,
        "-m",
        "pyinc_docs",
        "build",
        os.fspath(source),
        "-o",
        os.fspath(output),
        "--state-dir",
        os.fspath(state),
        "--title",
        TITLE,
        "--stats",
    ]

    processes = [
        subprocess.Popen(
            command,
            cwd=repository,
            env=environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for _index in range(2)
    ]
    completed = [process.communicate(timeout=60) for process in processes]

    for process, (stdout, stderr) in zip(processes, completed, strict=True):
        assert process.returncode == 0, stderr
        assert "created: -" in stdout
        assert "updated: -" in stdout
        assert "repaired: -" in stdout
        assert "deleted: -" in stdout
    assert _tree(output) == before
    reopened = _open(source, state)
    assert reopened.loaded_checkpoint is not None


def test_body_and_comment_edit_backdates_api_and_matches_fresh_tree(
    project: tuple[Path, Path, Path], tmp_path: Path
) -> None:
    source, output, state = project
    session, _result = _build(source, output, state)
    api = source / "api.py"
    text = api.read_text(encoding="utf-8")
    api.write_text(
        text.replace(
            '    return f"Hello {name}"',
            "    # The implementation is deliberately not part of the public API.\n"
            '    message = f"Hello {name}"\n'
            "    return message",
        ),
        encoding="utf-8",
    )

    session.db.reset_statistics()
    result = _reconcile(session, source, output)

    assert set(result.unchanged) == _expected_paths("samplepkg", "samplepkg.api")
    api_inspection = session.db.inspect(module_api, os.fspath(source), "samplepkg.api")
    decode_inspection = session.db.inspect(decoded_source, os.fspath(source), "samplepkg.api")
    render_inspection = session.db.inspect(render_module, os.fspath(source), "samplepkg.api")
    assert decode_inspection.last_recompute == "executed"
    # Later render roots request the already-backdated node again, so the most
    # recent verification is reuse while the last actual recomputation remains
    # the body-insensitive backdate we care about.
    assert api_inspection.last_decision == "reused"
    assert api_inspection.last_recompute == "backdated"
    assert render_inspection.last_decision == "reused"
    assert _tree(output) == _fresh_tree(source, tmp_path / "fresh-body")


def test_public_doc_and_signature_edit_is_localized_and_matches_fresh_tree(
    project: tuple[Path, Path, Path], tmp_path: Path
) -> None:
    source, output, state = project
    session, _result = _build(source, output, state)
    api = source / "api.py"
    text = api.read_text(encoding="utf-8")
    api.write_text(
        text.replace(
            "def greet(name: str) -> str:", "def greet(name: str, excited: bool = False) -> str:"
        ).replace('"""Return a greeting."""', '"""Return a polished greeting."""'),
        encoding="utf-8",
    )

    session.db.reset_statistics()
    result = _reconcile(session, source, output)

    assert set(result.updated) == {"modules/samplepkg.api.html", "symbols.json"}
    assert set(result.unchanged) == _expected_paths("samplepkg", "samplepkg.api") - set(
        result.updated
    )
    assert (
        session.db.inspect(render_module, os.fspath(source), "samplepkg.api").last_recompute
        == "executed"
    )
    assert (
        session.db.inspect(render_module, os.fspath(source), "samplepkg").last_decision == "reused"
    )
    assert _tree(output) == _fresh_tree(source, tmp_path / "fresh-public")


def test_public_symbol_addition_updates_surface_and_matches_fresh_tree(
    project: tuple[Path, Path, Path], tmp_path: Path
) -> None:
    source, output, state = project
    session, _result = _build(source, output, state)
    api = source / "api.py"
    api.write_text(
        api.read_text(encoding="utf-8")
        + '''

def farewell(name: str) -> str:
    """Return a farewell."""
    return f"Goodbye {name}"
''',
        encoding="utf-8",
    )

    result = _reconcile(session, source, output)

    assert set(result.updated) == {
        "index.html",
        "modules/samplepkg.api.html",
        "symbols.json",
    }
    assert set(result.unchanged) == _expected_paths("samplepkg", "samplepkg.api") - set(
        result.updated
    )
    assert _tree(output) == _fresh_tree(source, tmp_path / "fresh-symbol")


def test_one_hop_link_change_updates_only_the_dependent_page(
    project: tuple[Path, Path, Path], tmp_path: Path
) -> None:
    source, output, state = project
    (source / "other.py").write_text(
        '''"""Alternative models."""


class Widget:
    """An alternative widget."""
''',
        encoding="utf-8",
    )
    consumer = source / "consumer.py"
    consumer.write_text(
        '''"""Annotation consumer."""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .api import Widget


def accept(value: Widget) -> Widget:
    """Return a widget."""
    return value
''',
        encoding="utf-8",
    )
    session, _result = _build(source, output, state)
    consumer.write_text(
        consumer.read_text(encoding="utf-8").replace(
            "from .api import Widget", "from .other import Widget"
        ),
        encoding="utf-8",
    )

    session.db.reset_statistics()
    result = _reconcile(session, source, output)

    expected = _expected_paths(
        "samplepkg", "samplepkg.api", "samplepkg.consumer", "samplepkg.other"
    )
    assert result.updated == ("modules/samplepkg.consumer.html",)
    assert set(result.unchanged) == expected - set(result.updated)
    page = (output / "modules" / "samplepkg.consumer.html").read_text(encoding="utf-8")
    assert 'href="samplepkg.other.html#samplepkg.other.Widget"' in page
    assert 'href="samplepkg.api.html#samplepkg.api.Widget"' not in page
    assert (
        session.db.inspect(render_module, os.fspath(source), "samplepkg.api").last_decision
        == "reused"
    )
    assert _tree(output) == _fresh_tree(source, tmp_path / "fresh-link")


def test_title_change_updates_every_html_page_only(
    project: tuple[Path, Path, Path], tmp_path: Path
) -> None:
    source, output, state = project
    session, _result = _build(source, output, state)
    new_title = "Renamed API"
    session.db.set(PROJECT_CONFIG, (os.fspath(source), new_title))

    result = _reconcile(session, source, output)
    html_paths = {
        "index.html",
        "modules/samplepkg.html",
        "modules/samplepkg.api.html",
    }

    assert set(result.updated) == html_paths
    assert set(result.unchanged) == _expected_paths("samplepkg", "samplepkg.api") - html_paths
    assert _tree(output) == _fresh_tree(source, tmp_path / "fresh-title", title=new_title)


def test_module_add_and_remove_are_precise_and_match_fresh_trees(
    project: tuple[Path, Path, Path], tmp_path: Path
) -> None:
    source, output, state = project
    session, _result = _build(source, output, state)
    extra = source / "extra.py"
    extra.write_text(
        '''"""Extra module."""


def extra(value: int) -> int:
    """Return an extra value."""
    return value + 1
''',
        encoding="utf-8",
    )

    added = _reconcile(session, source, output)
    assert added.created == ("modules/samplepkg.extra.html",)
    assert set(added.updated) == {"index.html", "symbols.json"}
    assert set(added.unchanged) == _expected_paths("samplepkg", "samplepkg.api") - {
        "index.html",
        "symbols.json",
    }
    assert _tree(output) == _fresh_tree(source, tmp_path / "fresh-added")

    extra.unlink()
    removed = _reconcile(session, source, output)
    assert removed.deleted == ("modules/samplepkg.extra.html",)
    assert set(removed.updated) == {"index.html", "symbols.json"}
    assert set(removed.unchanged) == _expected_paths("samplepkg", "samplepkg.api") - {
        "index.html",
        "symbols.json",
    }
    assert _tree(output) == _fresh_tree(source, tmp_path / "fresh-removed")


def test_generated_file_tamper_is_repaired(
    project: tuple[Path, Path, Path],
) -> None:
    source, output, state = project
    session, _result = _build(source, output, state)
    target = output / "modules" / "samplepkg.api.html"
    expected = target.read_bytes()
    target.write_bytes(b"tampered\n")

    result = _reconcile(session, source, output)

    assert result.repaired == ("modules/samplepkg.api.html",)
    assert set(result.unchanged) == _expected_paths("samplepkg", "samplepkg.api") - set(
        result.repaired
    )
    assert target.read_bytes() == expected


def test_invalid_source_preserves_output_and_active_checkpoint(
    project: tuple[Path, Path, Path],
) -> None:
    source, output, state = project
    session, _result = _build(source, output, state)
    before_tree = _tree(output)
    pointer = state / "active.json"
    before_pointer = pointer.read_bytes()
    api = source / "api.py"
    valid = api.read_text(encoding="utf-8")
    api.write_text("def broken(:\n", encoding="utf-8")

    with pytest.raises(CompilationError, match="cannot parse samplepkg.api"):
        _reconcile(session, source, output)

    assert _tree(output) == before_tree
    assert pointer.read_bytes() == before_pointer

    api.write_text(valid.replace("Return a greeting.", "Return after recovery."), encoding="utf-8")
    recovered = _reconcile(session, source, output)
    assert set(recovered.updated) == {"modules/samplepkg.api.html", "symbols.json"}


def test_cache_loss_adopts_existing_site_and_deletes_stale_module(
    project: tuple[Path, Path, Path],
) -> None:
    source, output, state = project
    extra = source / "extra.py"
    extra.write_text('"""Extra module."""\n', encoding="utf-8")
    _session, _result = _build(source, output, state)
    all_paths = _expected_paths("samplepkg", "samplepkg.api", "samplepkg.extra")

    shutil.rmtree(state)
    adopted_session = _open(source, state)
    adopted = _reconcile(adopted_session, source, output)
    assert set(adopted.unchanged) == all_paths
    assert not adopted.created
    assert not adopted.deleted

    extra.unlink()
    shutil.rmtree(state)
    deletion_session = _open(source, state)
    deleted = _reconcile(deletion_session, source, output)
    assert deleted.deleted == ("modules/samplepkg.extra.html",)
    assert set(deleted.updated) == {"index.html", "symbols.json"}
    assert not (output / "modules" / "samplepkg.extra.html").exists()


def test_plan_reports_changes_without_mutating_site_ledger_or_pointer(
    project: tuple[Path, Path, Path],
) -> None:
    source, output, state = project
    session, _result = _build(source, output, state)
    api = source / "api.py"
    api.write_text(
        api.read_text(encoding="utf-8").replace("Return a greeting.", "Plan a greeting."),
        encoding="utf-8",
    )
    ledger = Path(ledger_directory(session, os.fspath(output)))
    before_site = _tree(output)
    before_ledger = _tree(ledger)
    before_pointer = (state / "active.json").read_bytes()

    planned = _reconcile(session, source, output, dry_run=True)

    assert planned.dry_run
    assert set(planned.updated) == {"modules/samplepkg.api.html", "symbols.json"}
    assert _tree(output) == before_site
    assert _tree(ledger) == before_ledger
    assert (state / "active.json").read_bytes() == before_pointer

    actual = _reconcile(session, source, output)
    assert actual.updated == planned.updated


def test_rendering_and_symbols_escape_untrusted_text(tmp_path: Path) -> None:
    source = tmp_path / "escapepkg"
    output = tmp_path / "site"
    state = tmp_path / "state"
    source.mkdir()
    (source / "__init__.py").write_text(
        '"""<script>alert("module")</script> & docs."""\n', encoding="utf-8"
    )
    (source / "api.py").write_text(
        '''"""API <module> & docs."""


def escape(value: str = "<tag>&") -> str:
    """<img src=x onerror=alert(1)> & "quoted"."""
    return value
''',
        encoding="utf-8",
    )
    title = '<Docs & "Tests">'

    _session, _result = _build(source, output, state, title=title)
    root_html = (output / "modules" / "escapepkg.html").read_text(encoding="utf-8")
    api_html = (output / "modules" / "escapepkg.api.html").read_text(encoding="utf-8")

    assert "<script>alert" not in root_html
    assert "&lt;script&gt;alert(&quot;" in root_html
    assert "&lt;Docs &amp; &quot;" in root_html
    assert "<img src=x" not in api_html
    assert "&lt;img src=x onerror=alert(1)&gt;" in api_html
    assert "&lt;tag&gt;&amp;" in api_html

    payload = json.loads((output / "symbols.json").read_bytes())
    escape_record = next(
        item for item in payload["symbols"] if item["qualified_name"] == "escapepkg.api.escape"
    )
    assert escape_record["summary"] == '<img src=x onerror=alert(1)> & "quoted".'
    search = (output / "assets" / "search.js").read_text(encoding="utf-8")
    assert "textContent" in search
    assert "innerHTML" not in search


def test_source_polling_uses_content_hashes_and_ignores_pycache_contents(
    project: tuple[Path, Path, Path],
) -> None:
    source, _output, _state = project
    api = source / "api.py"
    initial = source_poll_state(os.fspath(source))
    metadata = api.stat()

    os.utime(api, None)
    assert source_poll_state(os.fspath(source)) == initial

    text = api.read_text(encoding="utf-8")
    api.write_text(text.replace("Hello", "Hallo"), encoding="utf-8")
    os.utime(api, ns=(metadata.st_atime_ns, metadata.st_mtime_ns))
    changed = source_poll_state(os.fspath(source))
    assert changed != initial

    pycache = source / "__pycache__"
    pycache.mkdir()
    assert source_poll_state(os.fspath(source)) == changed
    (pycache / "api.pyc").write_bytes(b"first")
    assert source_poll_state(os.fspath(source)) == changed


def test_watch_debounce_coalesces_rapid_edits(
    project: tuple[Path, Path, Path],
) -> None:
    source, output, state = project
    session = _open(source, state)
    api = source / "api.py"
    now = 0.0
    cycle = 0
    successes: list[ReconcileResult] = []
    errors: list[BaseException] = []

    def sleep(seconds: float) -> None:
        nonlocal cycle, now
        now += seconds
        cycle += 1
        if cycle == 1:
            api.write_text(
                api.read_text(encoding="utf-8").replace(
                    "Return a greeting.", "Transitional greeting."
                ),
                encoding="utf-8",
            )
        elif cycle == 2:
            api.write_text(
                api.read_text(encoding="utf-8").replace(
                    "Transitional greeting.", "Settled greeting."
                ),
                encoding="utf-8",
            )

    watch_loop(
        session,
        os.fspath(source),
        os.fspath(output),
        interval_ms=100,
        debounce_ms=150,
        on_success=lambda result, _warnings: successes.append(result),
        on_error=errors.append,
        sleep=sleep,
        clock=lambda: now,
        max_cycles=4,
    )

    assert not errors
    assert len(successes) == 2
    page = (output / "modules" / "samplepkg.api.html").read_text(encoding="utf-8")
    assert "Settled greeting." in page
    assert "Transitional greeting." not in page


def test_watch_recovers_after_a_failed_settled_edit_without_publishing_it(
    project: tuple[Path, Path, Path],
) -> None:
    source, output, state = project
    session = _open(source, state)
    api = source / "api.py"
    valid = api.read_text(encoding="utf-8")
    now = 0.0
    cycle = 0
    successes: list[ReconcileResult] = []
    errors: list[BaseException] = []
    failure_snapshots: list[tuple[dict[str, bytes], bytes]] = []
    baseline_tree: dict[str, bytes] = {}
    baseline_pointer = b""

    def success(result: ReconcileResult, _warnings: tuple[str, ...]) -> None:
        nonlocal baseline_tree, baseline_pointer
        successes.append(result)
        if len(successes) == 1:
            baseline_tree = _tree(output)
            baseline_pointer = (state / "active.json").read_bytes()

    def error(failure: BaseException) -> None:
        errors.append(failure)
        failure_snapshots.append((_tree(output), (state / "active.json").read_bytes()))

    def sleep(seconds: float) -> None:
        nonlocal cycle, now
        now += seconds
        cycle += 1
        if cycle == 1:
            api.write_text("def broken(:\n", encoding="utf-8")
        elif cycle == 2:
            api.write_text(
                valid.replace("Return a greeting.", "Recovered greeting."),
                encoding="utf-8",
            )

    watch_loop(
        session,
        os.fspath(source),
        os.fspath(output),
        interval_ms=100,
        debounce_ms=0,
        on_success=success,
        on_error=error,
        sleep=sleep,
        clock=lambda: now,
        max_cycles=2,
    )

    assert len(errors) == 1
    assert len(successes) == 2
    assert failure_snapshots == [(baseline_tree, baseline_pointer)]
    assert "Recovered greeting." in (output / "modules" / "samplepkg.api.html").read_text(
        encoding="utf-8"
    )
