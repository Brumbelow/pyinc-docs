from __future__ import annotations

import json
import os
import subprocess
import sys
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import dataclass
from io import StringIO
from pathlib import Path
from typing import cast

import pytest

from pyinc_docs import cli
from pyinc_docs.cache import CacheSession, ledger_directory, open_cache, save_cache
from pyinc_docs.site import output_root_identity

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
_MARKER_NAME = ".pyinc-docs-state.json"


@dataclass(frozen=True)
class CliResult:
    returncode: int
    stdout: str
    stderr: str


def _invoke_main(*arguments: str) -> CliResult:
    stdout = StringIO()
    stderr = StringIO()
    with redirect_stdout(stdout), redirect_stderr(stderr):
        try:
            returncode = cli.main(list(arguments))
        except SystemExit as error:
            returncode = error.code if isinstance(error.code, int) else 1
    return CliResult(returncode, stdout.getvalue(), stderr.getvalue())


def _invoke_module(cwd: Path, *arguments: str) -> CliResult:
    environment = os.environ.copy()
    source_root = os.fspath(_PROJECT_ROOT / "src")
    inherited = environment.get("PYTHONPATH")
    environment["PYTHONPATH"] = (
        os.pathsep.join((source_root, inherited)) if inherited else source_root
    )
    completed = subprocess.run(
        [sys.executable, "-m", "pyinc_docs", *arguments],
        cwd=cwd,
        env=environment,
        text=True,
        capture_output=True,
        check=False,
    )
    return CliResult(completed.returncode, completed.stdout, completed.stderr)


def _write_package(root: Path, name: str = "sample_pkg") -> Path:
    package = root / name
    package.mkdir()
    (package / "__init__.py").write_text(
        '''"""The sample package used by command tests."""

from .api import Widget

__all__ = ("Widget",)
''',
        encoding="utf-8",
    )
    (package / "api.py").write_text(
        '''"""Public sample types."""

__all__ = ("Widget",)


class Widget:
    """A documented widget."""

    def __init__(self, name: str) -> None:
        """Create a named widget."""
        self.name = name

    @property
    def label(self) -> str:
        """Return the display label."""
        return self.name
''',
        encoding="utf-8",
    )
    return package


def _site_snapshot(root: Path) -> tuple[tuple[str, bytes], ...]:
    return tuple(
        (path.relative_to(root).as_posix(), path.read_bytes())
        for path in sorted(root.rglob("*"))
        if path.is_file()
    )


def _saved_cache(source: Path, state: Path) -> tuple[CacheSession, dict[str, object]]:
    session = open_cache(os.fspath(source), "Sample API", os.fspath(state))
    checkpoint = save_cache(session)
    assert checkpoint is not None
    payload = cast(
        dict[str, object],
        json.loads((state / "active.json").read_text(encoding="utf-8")),
    )
    return session, payload


def _write_pointer(state: Path, payload: dict[str, object]) -> None:
    (state / "active.json").write_text(
        json.dumps(payload, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def _symlink_or_skip(target: Path, link: Path, *, directory: bool) -> None:
    try:
        link.symlink_to(target, target_is_directory=directory)
    except (NotImplementedError, OSError) as error:
        pytest.skip(f"symbolic links are unavailable: {error}")


def test_build_stats_explain_and_cache_clean(tmp_path: Path) -> None:
    source = _write_package(tmp_path)
    output = tmp_path / "public-site"
    state = tmp_path / "compiler-state"

    built = _invoke_main(
        "build",
        os.fspath(source),
        "-o",
        os.fspath(output),
        "--state-dir",
        os.fspath(state),
        "--title",
        "Sample Reference",
        "--stats",
    )

    assert built.returncode == 0, built.stderr
    for category in ("created", "updated", "repaired", "deleted", "unchanged"):
        assert f"{category}:" in built.stdout
    assert "queries: executed=" in built.stdout
    assert "backdated=" in built.stdout
    assert "reused=" in built.stdout
    assert "resources: loaded=" in built.stdout
    assert "cache pointer is missing" in built.stderr
    assert (output / "index.html").is_file()
    assert (output / "symbols.json").is_file()
    assert (output / "assets" / "style.css").is_file()
    assert (output / "assets" / "search.js").is_file()
    assert (output / "modules" / "sample_pkg.html").is_file()
    assert (output / "modules" / "sample_pkg.api.html").is_file()
    assert "Sample Reference" in (output / "index.html").read_text(encoding="utf-8")
    assert (state / _MARKER_NAME).is_file()
    assert (state / "active.json").is_file()
    assert len(tuple((state / "actions").iterdir())) == 1
    assert not any(path.name.startswith(".pyinc") for path in output.rglob("*"))

    explained = _invoke_main(
        "explain",
        os.fspath(source),
        "sample_pkg.api",
        "--state-dir",
        os.fspath(state),
        "--title",
        "Sample Reference",
    )
    assert explained.returncode == 0, explained.stderr
    assert "pyinc-docs:linked-module-model-v1" in explained.stdout
    assert "last_recompute=" in explained.stdout

    cleaned = _invoke_main("cache", "clean", "--state-dir", os.fspath(state))
    assert cleaned == CliResult(0, "cache cleaned\n", "")
    assert not state.exists()
    assert output.is_dir()


def test_entrypoint_exit_codes_and_version() -> None:
    version = _invoke_main("--version")
    assert version == CliResult(0, "pyinc-docs 0.1.0\n", "")

    missing_command = _invoke_main()
    assert missing_command.returncode == 2
    assert "usage: pyinc-docs" in missing_command.stderr

    unknown_option = _invoke_main("build", "source", "--not-an-option")
    assert unknown_option.returncode == 2
    assert "unrecognized arguments" in unknown_option.stderr


def test_python_module_invocation_uses_process_exit_codes_and_defaults(tmp_path: Path) -> None:
    source = _write_package(tmp_path)

    version = _invoke_module(tmp_path, "--version")
    assert version == CliResult(0, "pyinc-docs 0.1.0\n", "")

    invalid = _invoke_module(tmp_path)
    assert invalid.returncode == 2
    assert "usage: pyinc-docs" in invalid.stderr

    built = _invoke_module(tmp_path, "build", source.name)
    assert built.returncode == 0, built.stderr
    assert (tmp_path / "site" / "index.html").is_file()
    assert (tmp_path / ".pyinc-docs" / "active.json").is_file()
    assert "sample_pkg API" in (tmp_path / "site" / "index.html").read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("pointer_text", "warning"),
    [
        ("{not-json\n", "cannot read cache metadata"),
        ('{"schema_version":0}\n', "cache pointer is corrupt"),
    ],
)
def test_corrupt_cache_pointer_starts_fresh_generation(
    tmp_path: Path,
    pointer_text: str,
    warning: str,
) -> None:
    source = _write_package(tmp_path)
    state = tmp_path / "state"
    original, _payload = _saved_cache(source, state)
    (state / "active.json").write_text(pointer_text, encoding="utf-8")

    refreshed = open_cache(os.fspath(source), "Sample API", os.fspath(state))

    assert refreshed.generation != original.generation
    assert refreshed.loaded_checkpoint is None
    assert any(warning in item for item in refreshed.warnings)
    assert any("starting a fresh generation" in item for item in refreshed.warnings)


def test_missing_active_generation_starts_fresh_generation(tmp_path: Path) -> None:
    source = _write_package(tmp_path)
    state = tmp_path / "state"
    original, payload = _saved_cache(source, state)
    payload["generation"] = "0" * 32
    _write_pointer(state, payload)

    refreshed = open_cache(os.fspath(source), "Sample API", os.fspath(state))

    assert refreshed.generation not in {original.generation, "0" * 32}
    assert refreshed.loaded_checkpoint is None
    assert refreshed.warnings == ["active cache generation is missing; starting a fresh generation"]


def test_missing_active_checkpoint_starts_fresh_generation(tmp_path: Path) -> None:
    source = _write_package(tmp_path)
    state = tmp_path / "state"
    original, payload = _saved_cache(source, state)
    payload["checkpoint"] = "ck" + "0" * 64
    _write_pointer(state, payload)

    refreshed = open_cache(os.fspath(source), "Sample API", os.fspath(state))

    assert refreshed.generation != original.generation
    assert refreshed.loaded_checkpoint is None
    assert len(refreshed.warnings) == 1
    assert refreshed.warnings[0].startswith("cannot load active checkpoint (")
    assert refreshed.warnings[0].endswith("); starting a fresh generation")


def test_valid_checkpoint_is_loaded_by_the_next_session(tmp_path: Path) -> None:
    source = _write_package(tmp_path)
    state = tmp_path / "state"
    original, payload = _saved_cache(source, state)

    reopened = open_cache(os.fspath(source), "Sample API", os.fspath(state))

    assert reopened.generation == original.generation
    assert reopened.loaded_checkpoint == payload["checkpoint"]
    assert reopened.warnings == []


def test_unmarked_nonempty_state_is_never_adopted(tmp_path: Path) -> None:
    source = _write_package(tmp_path)
    state = tmp_path / "state"
    output = tmp_path / "site"
    state.mkdir()
    sentinel = state / "keep.txt"
    sentinel.write_text("not compiler state\n", encoding="utf-8")

    result = _invoke_main(
        "build",
        os.fspath(source),
        "-o",
        os.fspath(output),
        "--state-dir",
        os.fspath(state),
    )

    assert result.returncode == 1
    assert "refusing to initialize non-empty unmarked cache directory" in result.stderr
    assert sentinel.read_text(encoding="utf-8") == "not compiler state\n"
    assert not output.exists()


def test_cache_clean_requires_the_exact_marker_and_known_entries(tmp_path: Path) -> None:
    wrong_marker = tmp_path / "wrong-marker"
    wrong_marker.mkdir()
    (wrong_marker / _MARKER_NAME).write_text(
        '{"schema_version":1,"tool":"another-tool"}\n',
        encoding="utf-8",
    )

    wrong = _invoke_main("cache", "clean", "--state-dir", os.fspath(wrong_marker))
    assert wrong.returncode == 1
    assert "does not identify pyinc-docs state" in wrong.stderr
    assert wrong_marker.is_dir()

    source = _write_package(tmp_path)
    state = tmp_path / "state"
    open_cache(os.fspath(source), "Sample API", os.fspath(state))
    unknown = state / "notes.txt"
    unknown.write_text("keep\n", encoding="utf-8")

    guarded = _invoke_main("cache", "clean", "--state-dir", os.fspath(state))
    assert guarded.returncode == 1
    assert "unknown entries: notes.txt" in guarded.stderr
    assert unknown.is_file()


def test_cache_clean_refuses_symlinks_inside_owned_state(tmp_path: Path) -> None:
    source = _write_package(tmp_path)
    state = tmp_path / "state"
    session = open_cache(os.fspath(source), "Sample API", os.fspath(state))
    outside = tmp_path / "outside"
    outside.mkdir()
    link = state / "generations" / session.generation / "escape"
    _symlink_or_skip(outside, link, directory=True)

    result = _invoke_main("cache", "clean", "--state-dir", os.fspath(state))

    assert result.returncode == 1
    assert "cache cleanup refuses symbolic link" in result.stderr
    assert link.is_symlink()
    assert outside.is_dir()


def test_cache_marker_may_not_be_a_symlink(tmp_path: Path) -> None:
    state = tmp_path / "state"
    state.mkdir()
    marker_target = tmp_path / "marker.json"
    marker_target.write_text(
        '{"schema_version":1,"tool":"pyinc-docs"}\n',
        encoding="utf-8",
    )
    _symlink_or_skip(marker_target, state / _MARKER_NAME, directory=False)

    result = _invoke_main("cache", "clean", "--state-dir", os.fspath(state))

    assert result.returncode == 1
    assert "cache marker is not a regular file" in result.stderr
    assert marker_target.is_file()


def test_ledgers_are_keyed_by_resolved_output_root(tmp_path: Path) -> None:
    source = _write_package(tmp_path)
    state = tmp_path / "state"
    session = open_cache(os.fspath(source), "Sample API", os.fspath(state))
    output_one = tmp_path / "one"
    equivalent_one = os.path.join(os.fspath(tmp_path), "one", "..", "one")
    output_two = tmp_path / "two"

    first = Path(ledger_directory(session, os.fspath(output_one)))
    equivalent = Path(ledger_directory(session, equivalent_one))
    second = Path(ledger_directory(session, os.fspath(output_two)))

    assert first == equivalent
    assert first != second
    assert first.parent == state / "actions"
    assert first.name == output_root_identity(os.fspath(output_one))
    assert second.name == output_root_identity(os.fspath(output_two))
    assert len(first.name) == 64
    assert set(first.name) <= set("0123456789abcdef")
    assert {path.name for path in (state / "actions").iterdir()} == {
        first.name,
        second.name,
    }
    assert not output_one.exists()
    assert not output_two.exists()


def test_source_shapes_and_optional_directory_types_are_validated(tmp_path: Path) -> None:
    output = tmp_path / "site"

    missing = _invoke_main(
        "build",
        os.fspath(tmp_path / "missing"),
        "-o",
        os.fspath(output),
        "--state-dir",
        os.fspath(tmp_path / "state-missing"),
    )
    assert missing.returncode == 1
    assert "source package does not exist" in missing.stderr

    source_file = tmp_path / "module.py"
    source_file.write_text("pass\n", encoding="utf-8")
    regular_file = _invoke_main(
        "build",
        os.fspath(source_file),
        "-o",
        os.fspath(output),
        "--state-dir",
        os.fspath(tmp_path / "state-file-source"),
    )
    assert regular_file.returncode == 1
    assert "source package is not a regular directory" in regular_file.stderr

    no_init = tmp_path / "no_init"
    no_init.mkdir()
    missing_init = _invoke_main(
        "build",
        os.fspath(no_init),
        "-o",
        os.fspath(output),
        "--state-dir",
        os.fspath(tmp_path / "state-no-init"),
    )
    assert missing_init.returncode == 1
    assert "source package requires a regular __init__.py" in missing_init.stderr

    source = _write_package(tmp_path)
    output_file = tmp_path / "output-file"
    output_file.write_text("occupied\n", encoding="utf-8")
    bad_output = _invoke_main(
        "build",
        os.fspath(source),
        "-o",
        os.fspath(output_file),
        "--state-dir",
        os.fspath(tmp_path / "state-output-file"),
    )
    assert bad_output.returncode == 1
    assert "output directory must be a regular directory or absent" in bad_output.stderr

    state_file = tmp_path / "state-file"
    state_file.write_text("occupied\n", encoding="utf-8")
    bad_state = _invoke_main(
        "build",
        os.fspath(source),
        "-o",
        os.fspath(tmp_path / "other-output"),
        "--state-dir",
        os.fspath(state_file),
    )
    assert bad_state.returncode == 1
    assert "state directory must be a regular directory or absent" in bad_state.stderr


def test_source_and_destination_roots_may_not_overlap(tmp_path: Path) -> None:
    source = _write_package(tmp_path)

    output_in_source = _invoke_main(
        "build",
        os.fspath(source),
        "-o",
        os.fspath(source / "site"),
        "--state-dir",
        os.fspath(tmp_path / "state-one"),
    )
    assert output_in_source.returncode == 1
    assert "source and output directories may not overlap" in output_in_source.stderr

    state_in_source = _invoke_main(
        "build",
        os.fspath(source),
        "-o",
        os.fspath(tmp_path / "output-two"),
        "--state-dir",
        os.fspath(source / ".state"),
    )
    assert state_in_source.returncode == 1
    assert "source and state directories may not overlap" in state_in_source.stderr

    shared = tmp_path / "shared"
    output_and_state = _invoke_main(
        "build",
        os.fspath(source),
        "-o",
        os.fspath(shared),
        "--state-dir",
        os.fspath(shared),
    )
    assert output_and_state.returncode == 1
    assert "output and state directories may not overlap" in output_and_state.stderr

    empty_title = _invoke_main(
        "build",
        os.fspath(source),
        "-o",
        os.fspath(tmp_path / "output-three"),
        "--state-dir",
        os.fspath(tmp_path / "state-three"),
        "--title",
        "   ",
    )
    assert empty_title.returncode == 1
    assert "--title may not be empty" in empty_title.stderr


def test_source_and_output_symlinks_are_rejected(tmp_path: Path) -> None:
    source = _write_package(tmp_path)
    source_link = tmp_path / "source-link"
    _symlink_or_skip(source, source_link, directory=True)

    linked_source = _invoke_main(
        "build",
        os.fspath(source_link),
        "-o",
        os.fspath(tmp_path / "site-one"),
        "--state-dir",
        os.fspath(tmp_path / "state-one"),
    )
    assert linked_source.returncode == 1
    assert "source package may not be a symbolic link" in linked_source.stderr

    output_target = tmp_path / "output-target"
    output_target.mkdir()
    output_link = tmp_path / "output-link"
    _symlink_or_skip(output_target, output_link, directory=True)
    linked_output = _invoke_main(
        "build",
        os.fspath(source),
        "-o",
        os.fspath(output_link),
        "--state-dir",
        os.fspath(tmp_path / "state-two"),
    )
    assert linked_output.returncode == 1
    assert "output directory must be a regular directory or absent" in linked_output.stderr


def test_plan_never_mutates_the_site(tmp_path: Path) -> None:
    source = _write_package(tmp_path)
    output = tmp_path / "site"
    state = tmp_path / "state"
    arguments = (
        os.fspath(source),
        "-o",
        os.fspath(output),
        "--state-dir",
        os.fspath(state),
        "--title",
        "Sample API",
    )

    initial_plan = _invoke_main("plan", *arguments)
    assert initial_plan.returncode == 0, initial_plan.stderr
    assert "mode: plan" in initial_plan.stdout
    assert "created:" in initial_plan.stdout
    assert not output.exists()

    built = _invoke_main("build", *arguments)
    assert built.returncode == 0, built.stderr
    before = _site_snapshot(output)
    assert before

    module = source / "api.py"
    module.write_text(
        module.read_text(encoding="utf-8").replace(
            "A documented widget.",
            "A newly documented widget.",
        ),
        encoding="utf-8",
    )
    changed_plan = _invoke_main("plan", *arguments)

    assert changed_plan.returncode == 0, changed_plan.stderr
    assert "mode: plan" in changed_plan.stdout
    assert "updated:" in changed_plan.stdout
    assert _site_snapshot(output) == before


@pytest.mark.parametrize(
    ("option", "value", "message"),
    [
        ("--interval-ms", "0", "--interval-ms must be greater than zero"),
        ("--interval-ms", "-1", "--interval-ms must be greater than zero"),
        ("--debounce-ms", "-1", "--debounce-ms may not be negative"),
    ],
)
def test_watch_timing_ranges_are_validated_before_state_creation(
    tmp_path: Path,
    option: str,
    value: str,
    message: str,
) -> None:
    source = _write_package(tmp_path)
    state = tmp_path / "state"
    result = _invoke_main(
        "watch",
        os.fspath(source),
        "-o",
        os.fspath(tmp_path / "site"),
        "--state-dir",
        os.fspath(state),
        option,
        value,
    )

    assert result.returncode == 1
    assert message in result.stderr
    assert not state.exists()


def test_watch_timing_must_be_an_integer(tmp_path: Path) -> None:
    source = _write_package(tmp_path)
    result = _invoke_main("watch", os.fspath(source), "--interval-ms", "soon")

    assert result.returncode == 2
    assert "invalid int value" in result.stderr


def test_watch_ctrl_c_is_a_clean_success(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = _write_package(tmp_path)
    output = tmp_path / "site"
    state = tmp_path / "state"
    observed: dict[str, object] = {}

    def interrupting_watch(*arguments: object, **options: object) -> None:
        observed["arguments"] = arguments
        observed.update(options)
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "watch_loop", interrupting_watch)
    result = _invoke_main(
        "watch",
        os.fspath(source),
        "-o",
        os.fspath(output),
        "--state-dir",
        os.fspath(state),
        "--title",
        "Watched API",
        "--interval-ms",
        "17",
        "--debounce-ms",
        "9",
        "--stats",
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout == f"watching: {source.resolve()}\nwatch stopped\n"
    assert result.stderr == ""
    assert observed["interval_ms"] == 17
    assert observed["debounce_ms"] == 9
    arguments = cast(tuple[object, ...], observed["arguments"])
    assert arguments[1:] == (os.fspath(source.resolve()), os.fspath(output.resolve()))
    assert callable(observed["on_success"])
    assert callable(observed["on_error"])
    assert (state / _MARKER_NAME).is_file()
    assert not output.exists()
