from __future__ import annotations

import json
import os
import runpy
from pathlib import Path
from typing import Any, cast

import pytest
from pyinc import Database, FileSystemArtifactStore, PyIncError, ReconcileResult

from pyinc_docs import cache as cache_module
from pyinc_docs import cli, render, resources, site, watch
from pyinc_docs.analysis import PROJECT_CONFIG
from pyinc_docs.cache import CacheSession, clean_cache, ledger_directory, open_cache, save_cache
from pyinc_docs.errors import CacheError, CompilationError


def _package(tmp_path: Path, name: str = "edgepkg") -> Path:
    source = tmp_path / name
    source.mkdir()
    (source / "__init__.py").write_text('"""Edge package."""\n', encoding="utf-8")
    return source


def _marker(state: Path) -> None:
    state.mkdir()
    (state / ".pyinc-docs-state.json").write_text(
        '{"schema_version":1,"tool":"pyinc-docs"}\n', encoding="utf-8"
    )


def _symlink_or_skip(target: Path, link: Path, *, directory: bool = False) -> None:
    try:
        link.symlink_to(target, target_is_directory=directory)
    except (NotImplementedError, OSError) as error:
        pytest.skip(f"symbolic links are unavailable: {error}")


def _fifo_or_skip(path: Path) -> None:
    try:
        os.mkfifo(path)
    except (AttributeError, NotImplementedError, OSError) as error:
        pytest.skip(f"special files are unavailable: {error}")


def test_module_entrypoint_propagates_main_status(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "main", lambda: 7)

    with pytest.raises(SystemExit) as stopped:
        runpy.run_module("pyinc_docs.__main__", run_name="__main__")

    assert stopped.value.code == 7


def test_directory_resources_report_missing_files_and_entry_kinds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    missing = tmp_path / "missing"
    regular = tmp_path / "data.bin"
    regular.write_bytes(b"data")
    directory = tmp_path / "tree"
    directory.mkdir()
    (directory / "child").mkdir()
    (directory / "value.py").write_text("value = 1\n", encoding="utf-8")

    assert resources._directory_snapshot(os.fspath(missing)) == ("missing", ())
    assert resources._directory_snapshot(os.fspath(regular)) == ("file", ())
    snapshot = resources._directory_snapshot(os.fspath(directory))
    assert snapshot == (
        "directory",
        (("child", "directory"), ("value.py", "file")),
    )

    tracked = resources.DirectoryEntriesResource()
    db = Database(mode="strict")
    assert tracked.probe(os.fspath(directory)) == snapshot
    assert tracked.load(db, os.fspath(directory)) == snapshot
    assert tracked.probe_and_load(db, os.fspath(directory)) == (snapshot, snapshot)

    def vanished(_path: str) -> Any:
        raise FileNotFoundError

    monkeypatch.setattr(os, "scandir", vanished)
    assert resources._directory_snapshot(os.fspath(directory)) == ("missing", ())


def test_directory_and_source_resources_reject_or_track_unusual_entries(tmp_path: Path) -> None:
    directory = tmp_path / "tree"
    directory.mkdir()
    special = directory / "pipe"
    _fifo_or_skip(special)

    assert resources._directory_snapshot(os.fspath(special)) == ("other", ())
    assert resources._directory_snapshot(os.fspath(directory)) == (
        "directory",
        (("pipe", "other"),),
    )

    missing = tmp_path / "removed.py"
    tracked = resources.SourceBinaryFileResource()
    db = Database(mode="strict")
    assert tracked.probe(os.fspath(missing))[0] == "missing"
    assert tracked.load(db, os.fspath(missing)) == resources.MISSING_SOURCE_BYTES
    assert tracked.probe_and_load(db, os.fspath(missing)) == (
        ("missing",),
        resources.MISSING_SOURCE_BYTES,
    )


@pytest.mark.parametrize(
    ("generation", "expected"),
    [
        (None, False),
        ("0" * 31, False),
        ("g" * 32, False),
        ("0123456789abcdef" * 2, True),
    ],
)
def test_generation_keys_are_strictly_validated(generation: object, expected: bool) -> None:
    assert cache_module._valid_generation(generation) is expected


@pytest.mark.parametrize(
    ("checkpoint", "expected"),
    [
        (None, False),
        ("ck" + "0" * 63, False),
        ("xx" + "0" * 64, False),
        ("ck" + "g" * 64, False),
        ("ck" + "0123456789abcdef" * 4, True),
    ],
)
def test_checkpoint_keys_are_strictly_validated(checkpoint: object, expected: bool) -> None:
    assert cache_module._valid_checkpoint(checkpoint) is expected


def test_validating_store_rejects_missing_and_corrupt_objects(tmp_path: Path) -> None:
    backing = FileSystemArtifactStore(tmp_path / "objects")
    store = cache_module._ValidatingStore(backing)
    digest = "0" * 64

    assert store.get(digest) is None
    assert store.damaged

    store.damaged = False
    backing.put(digest, b"not the named object")
    assert not store.contains(digest)
    assert store.damaged

    store.damaged = False
    payload = b"valid object"
    import hashlib

    valid_digest = hashlib.sha256(payload).hexdigest()
    store.put(valid_digest, payload)
    assert store.get(valid_digest) == payload
    assert not store.damaged


def test_atomic_metadata_failure_removes_the_temporary_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "active.json"

    def fail_replace(_source: str, _target: Path) -> None:
        raise OSError("publication failed")

    monkeypatch.setattr(os, "replace", fail_replace)
    with pytest.raises(OSError, match="publication failed"):
        cache_module._atomic_json(target, {"schema_version": 1})

    assert not target.exists()
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("shape", ["state-file", "marker-directory", "pointer-directory"])
def test_cache_open_refuses_unsafe_state_metadata(tmp_path: Path, shape: str) -> None:
    state = tmp_path / "state"
    if shape == "state-file":
        state.write_text("occupied\n", encoding="utf-8")
        message = "cache state is not a regular directory"
    else:
        _marker(state)
        if shape == "marker-directory":
            (state / ".pyinc-docs-state.json").unlink()
            (state / ".pyinc-docs-state.json").mkdir()
            message = "cache marker is not a regular file"
        else:
            (state / "active.json").mkdir()
            message = "cache pointer is not a regular file"

    with pytest.raises(CacheError, match=message):
        open_cache("source", "Title", os.fspath(state))


def test_cache_generation_and_ledger_paths_must_remain_directories(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = tmp_path / "generation-state"
    _marker(state)
    generations = state / "generations"
    generations.write_text("occupied\n", encoding="utf-8")
    mkdir = Path.mkdir

    def preserve_unsafe_path(
        path: Path,
        mode: int = 0o777,
        parents: bool = False,
        exist_ok: bool = False,
    ) -> None:
        if path == generations:
            return
        mkdir(path, mode=mode, parents=parents, exist_ok=exist_ok)

    monkeypatch.setattr(Path, "mkdir", preserve_unsafe_path)
    with pytest.raises(CacheError, match="cache generations path is unsafe"):
        open_cache("source", "Title", os.fspath(state))
    monkeypatch.setattr(Path, "mkdir", mkdir)

    source = _package(tmp_path)
    ledger_state = tmp_path / "ledger-state"
    session = open_cache(os.fspath(source), "Title", os.fspath(ledger_state))
    actions = ledger_state / "actions"
    actions.write_text("occupied\n", encoding="utf-8")
    with pytest.raises(CacheError, match="cannot create action-state directory"):
        ledger_directory(session, os.fspath(tmp_path / "site-one"))

    def preserve_actions(
        path: Path,
        mode: int = 0o777,
        parents: bool = False,
        exist_ok: bool = False,
    ) -> None:
        if path != actions:
            mkdir(path, mode=mode, parents=parents, exist_ok=exist_ok)

    monkeypatch.setattr(Path, "mkdir", preserve_actions)
    with pytest.raises(CacheError, match="action-state directory is unsafe"):
        ledger_directory(session, os.fspath(tmp_path / "site-one"))
    monkeypatch.setattr(Path, "mkdir", mkdir)

    actions.unlink()
    actions.mkdir()
    identity = site.output_root_identity(os.fspath(tmp_path / "site-two"))
    ledger = actions / identity
    ledger.write_text("occupied\n", encoding="utf-8")
    with pytest.raises(CacheError, match="cannot create output action ledger"):
        ledger_directory(session, os.fspath(tmp_path / "site-two"))

    def preserve_ledger(
        path: Path,
        mode: int = 0o777,
        parents: bool = False,
        exist_ok: bool = False,
    ) -> None:
        if path != ledger:
            mkdir(path, mode=mode, parents=parents, exist_ok=exist_ok)

    monkeypatch.setattr(Path, "mkdir", preserve_ledger)
    with pytest.raises(CacheError, match="output action ledger is unsafe"):
        ledger_directory(session, os.fspath(tmp_path / "site-two"))


def test_failed_checkpoint_save_is_nonfatal_and_warns(tmp_path: Path) -> None:
    class FailingDatabase:
        def save_checkpoint(self, *, store: object) -> str:
            del store
            raise ValueError("bad checkpoint")

    session = CacheSession(
        db=cast(Database, FailingDatabase()),
        store=cast(Any, object()),
        state_dir=tmp_path,
        generation="0" * 32,
    )

    assert save_cache(session) is None
    assert session.warnings == ["cannot save cache checkpoint: bad checkpoint"]
    assert session.loaded_checkpoint is None


def test_cache_clean_refuses_missing_markers_unsafe_pointers_and_special_files(
    tmp_path: Path,
) -> None:
    with pytest.raises(CacheError, match="cache state does not exist"):
        clean_cache(os.fspath(tmp_path / "missing"))

    unmarked = tmp_path / "unmarked"
    unmarked.mkdir()
    with pytest.raises(CacheError, match="cache marker is missing"):
        clean_cache(os.fspath(unmarked))

    unsafe_pointer = tmp_path / "unsafe-pointer"
    _marker(unsafe_pointer)
    (unsafe_pointer / "active.json").mkdir()
    with pytest.raises(CacheError, match="cache cleanup refuses unsafe pointer"):
        clean_cache(os.fspath(unsafe_pointer))

    special_tree = tmp_path / "special-tree"
    _marker(special_tree)
    generations = special_tree / "generations"
    generations.mkdir()
    _fifo_or_skip(generations / "pipe")
    with pytest.raises(CacheError, match="cache cleanup refuses special file"):
        clean_cache(os.fspath(special_tree))


@pytest.mark.parametrize(
    "payload",
    [
        b"not json",
        b"[]",
        b'{"generator":"other","schema_version":1,"symbols":[]}',
        b'{"generator":"pyinc-docs","schema_version":0,"symbols":[]}',
        b'{"generator":"pyinc-docs","schema_version":1,"symbols":{}}',
    ],
)
def test_malformed_public_indexes_are_never_adopted(tmp_path: Path, payload: bytes) -> None:
    output = tmp_path / "site"
    output.mkdir()
    (output / "symbols.json").write_bytes(payload)

    assert site._prior_generated_outputs(output) == ()


def test_prior_index_adoption_filters_untrusted_module_records(tmp_path: Path) -> None:
    output = tmp_path / "site"
    output.mkdir()
    (output / "index.html").write_bytes(b"index")
    (output / "symbols.json").write_text(
        json.dumps(
            {
                "generator": "pyinc-docs",
                "schema_version": 1,
                "symbols": [
                    "not a record",
                    {"kind": "function", "module": "edgepkg"},
                    {"kind": "module", "module": 1},
                    {"kind": "module", "module": "bad-name"},
                    {"kind": "module", "module": "edgepkg"},
                ],
            }
        ),
        encoding="utf-8",
    )

    assert site._prior_generated_outputs(output) == (
        ("index.html", b"index"),
        ("symbols.json", (output / "symbols.json").read_bytes()),
    )


def test_prior_outputs_and_action_ledgers_may_not_be_links(tmp_path: Path) -> None:
    output = tmp_path / "site"
    output.mkdir()
    outside = tmp_path / "outside.json"
    outside.write_text("{}\n", encoding="utf-8")
    _symlink_or_skip(outside, output / "symbols.json")
    with pytest.raises(CompilationError, match="prior generated output is not a regular file"):
        site._prior_generated_outputs(output)

    ledger = tmp_path / "ledger"
    ledger.mkdir()
    _symlink_or_skip(outside, ledger / site._MANIFEST_NAME)
    with pytest.raises(CompilationError, match="action ledger is not a regular file"):
        site._ledger_exists(ledger)


def test_prior_output_reads_reject_unsafe_roots_and_intermediate_parents(
    tmp_path: Path,
) -> None:
    missing = tmp_path / "missing"
    assert site._regular_bytes(missing, "symbols.json") is None

    root_file = tmp_path / "site-file"
    root_file.write_text("occupied\n", encoding="utf-8")
    with pytest.raises(CompilationError, match="output root is not a regular directory"):
        site._regular_bytes(root_file, "symbols.json")

    root_target = tmp_path / "site-target"
    root_target.mkdir()
    linked_root = tmp_path / "site-link"
    _symlink_or_skip(root_target, linked_root, directory=True)
    with pytest.raises(CompilationError, match="output root is not a regular directory"):
        site._regular_bytes(linked_root, "symbols.json")

    output = tmp_path / "site"
    output.mkdir()
    assert site._regular_bytes(output, "assets/style.css") is None
    assets = output / "assets"
    assets.write_text("occupied\n", encoding="utf-8")
    with pytest.raises(CompilationError, match="output parent is unsafe"):
        site._regular_bytes(output, "assets/style.css")

    assets.unlink()
    assets_target = tmp_path / "assets-target"
    assets_target.mkdir()
    _symlink_or_skip(assets_target, assets, directory=True)
    with pytest.raises(CompilationError, match="output parent is unsafe"):
        site._regular_bytes(output, "assets/style.css")


def test_render_helpers_handle_paragraphs_invalid_links_and_mismatched_configuration() -> None:
    assert render._doc_html("first\nline\n\nsecond") == (
        '<p class="doc">first<br>\nline</p>\n<p class="doc">second</p>'
    )
    assert render._signature_html("abcdef", ((2, 2, "x"), (1, 4, "ok"), (3, 6, "x"))) == (
        'a<a href="ok">bcd</a>ef'
    )

    db = Database(mode="strict")
    db.set(PROJECT_CONFIG, ("configured", "Title"))
    with pytest.raises(ValueError, match="configuration does not match"):
        render.configured_title(db, "requested")


def test_source_polling_reports_invalid_roots_and_tree_entries(tmp_path: Path) -> None:
    missing = tmp_path / "missing"
    with pytest.raises(CompilationError, match="watched source path is missing"):
        watch.source_poll_state(os.fspath(missing))
    assert watch._safe_poll_state(os.fspath(missing))[0][:2] == (
        "<poll-error>",
        "CompilationError",
    )

    regular = tmp_path / "regular"
    regular.write_text("not a directory\n", encoding="utf-8")
    with pytest.raises(CompilationError, match="watched source path is not a directory"):
        watch.source_poll_state(os.fspath(regular))

    target = tmp_path / "target"
    target.mkdir()
    linked_root = tmp_path / "linked-root"
    _symlink_or_skip(target, linked_root, directory=True)
    with pytest.raises(CompilationError, match="watched source path is a symbolic link"):
        watch.source_poll_state(os.fspath(linked_root))


def test_source_polling_rejects_links_and_records_special_files(tmp_path: Path) -> None:
    source = _package(tmp_path)
    outside = tmp_path / "outside.py"
    outside.write_text("value = 1\n", encoding="utf-8")
    _symlink_or_skip(outside, source / "linked.py")
    with pytest.raises(CompilationError, match="watched source contains a symbolic link"):
        watch.source_poll_state(os.fspath(source))

    (source / "linked.py").unlink()
    _fifo_or_skip(source / "pipe")
    assert ("pipe", "other", "") in watch.source_poll_state(os.fspath(source))


def test_watch_reports_pyinc_failures_on_initial_and_settled_builds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _package(tmp_path)
    state = tmp_path / "state"
    session = open_cache(os.fspath(source), "Title", os.fspath(state))
    failures: list[BaseException] = []
    polls = iter(((("initial", "file", ""),), (("changed", "file", ""),)))

    def fail_compile(*_arguments: object) -> tuple[ReconcileResult, tuple[str, ...]]:
        raise PyIncError("query failed")

    monkeypatch.setattr(watch, "_compile", fail_compile)
    monkeypatch.setattr(watch, "_safe_poll_state", lambda _source: next(polls))

    watch.watch_loop(
        session,
        os.fspath(source),
        os.fspath(tmp_path / "site"),
        interval_ms=1,
        debounce_ms=0,
        on_success=lambda _result, _warnings: pytest.fail("build unexpectedly succeeded"),
        on_error=failures.append,
        sleep=lambda _seconds: None,
        clock=lambda: 1.0,
        max_cycles=1,
    )

    assert [str(error) for error in failures] == ["query failed", "query failed"]


def test_watch_cli_callbacks_print_failures_results_and_statistics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    source = _package(tmp_path)
    state = tmp_path / "state"

    def exercise_callbacks(
        _session: CacheSession,
        _source: str,
        _output: str,
        **options: object,
    ) -> None:
        on_error = cast(Any, options["on_error"])
        on_success = cast(Any, options["on_success"])
        on_error(PyIncError("temporary failure"))
        on_success(
            ReconcileResult(
                created=("index.html",),
                updated=(),
                repaired=(),
                deleted=(),
                unchanged=(),
                dry_run=False,
            ),
            ("compiler warning",),
        )
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "watch_loop", exercise_callbacks)
    status = cli.main(
        [
            "watch",
            os.fspath(source),
            "-o",
            os.fspath(tmp_path / "site"),
            "--state-dir",
            os.fspath(state),
            "--stats",
        ]
    )
    captured = capsys.readouterr()

    assert status == 0
    assert "error: temporary failure" in captured.err
    assert "warning: compiler warning" in captured.err
    assert "created: index.html" in captured.out
    assert "queries: executed=" in captured.out
    assert captured.out.endswith("watch stopped\n")


def test_cli_handles_explain_failures_and_unknown_internal_commands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _package(tmp_path)

    def missing_module(*_args: object) -> None:
        raise CompilationError("module is missing")

    monkeypatch.setattr(cli, "module_record", missing_module)
    assert (
        cli.main(
            [
                "explain",
                os.fspath(source),
                "edgepkg.missing",
                "--state-dir",
                os.fspath(tmp_path / "state"),
            ]
        )
        == 1
    )

    class Parser:
        def parse_args(self, _argv: object) -> Any:
            return type("Args", (), {"command": "unknown"})()

    monkeypatch.setattr(cli, "_parser", Parser)
    assert cli.main([]) == 2
