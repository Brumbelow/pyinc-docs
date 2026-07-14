# Development and Verification

## Local environment

```console
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e '.[dev]'
```

Run the complete local gate:

```console
pytest --cov=pyinc_docs --cov-branch --cov-report=term-missing --cov-fail-under=90
python -m mypy
python -m ruff check src tests examples
python -m ruff format --check src tests examples
python -m pytest --doctest-modules examples/tutorial
```

The implementation imports pyinc exclusively through its documented top-level
API. Imports from `pyinc.<implementation-module>` are rejected by CI.

## Incremental correctness matrix

Tests cover both the final files and the work decisions that produced them.

| Scenario | Required observation |
|---|---|
| Cold build | All desired paths are created with deterministic bytes. |
| Same-process no-op | Analysis/render nodes reuse; action paths are unchanged. |
| Second process | Valid checkpoint produces zero query executions when source is unchanged. |
| Formatting/body-only edit | Analysis executes and backdates before render. |
| Docstring/signature edit | Only affected analysis, links, pages, and records change. |
| Public-symbol edit | Workspace surface and dependent outputs update. |
| One-hop link edit | Only dependent linked module models update. |
| Title edit | Title-bearing output queries fan out; source analysis reuses. |
| Module add/remove | Discovery changes and module output is created or deleted. |
| Output tamper | Desired queries reuse and the action reports a repair. |
| Invalid source | Existing site and checkpoint remain unchanged. |
| Cache loss/corruption | A warning and correct cold rebuild replace reliance on bad state. |
| Concurrent no-op | Both processes complete without partial or divergent state. |
| Watch burst | Multiple rapid edits coalesce into one settled rebuild. |
| Watch failure/recovery | Failure preserves output; a later valid edit succeeds. |

After every edit scenario, the test builds the same source with a new database,
empty state, and empty output root. The warm and fresh output trees must be
byte-for-byte identical. Tests assert relevant `executed`, `backdated`, and
`reused` node decisions plus exact `created`, `updated`, `repaired`, `deleted`,
and `unchanged` action categories. They do not assert timings.

## Distribution validation

Build both artifacts:

```console
python -m build
python -m twine check dist/*
```

Then create a clean virtual environment outside the checkout, install the wheel
and its declared dependency, and run the installed command:

```console
tmpdir="$(mktemp -d)"
python -m venv "$tmpdir/venv"
"$tmpdir/venv/bin/python" -m pip install dist/*.whl
cd "$tmpdir"
"$tmpdir/venv/bin/pyinc-docs" --version
"$tmpdir/venv/bin/pyinc-docs" build \
  "$OLDPWD/examples/tutorial/acme_widgets" \
  -o "$tmpdir/site"
```

The installed-wheel test also checks that `pyinc_docs` imports from the virtual
environment rather than the checkout and that the wheel contains `py.typed`.

## CI matrix

CI runs tests on Linux, macOS, and Windows with Python 3.11, 3.12, 3.13, and
3.14. Each combination runs once against exact `pyinc==3.0.0` and once against
the newest package satisfying `pyinc>=3.0,<4`.

An Ubuntu quality job runs strict mypy, Ruff lint and formatting checks,
documentation examples, branch coverage at or above 90%, private-pyinc-import
rejection, and self-documentation. A separate distribution job validates the
wheel and sdist from outside the checkout.
