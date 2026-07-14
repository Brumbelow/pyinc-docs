# Getting Started

## Install

`pyinc-docs` supports Python 3.11 through 3.14.

```console
python -m pip install pyinc-docs
pyinc-docs --version
```

For a checkout:

```console
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e '.[dev]'
```

The tutorial commands below run from the repository root. With only the PyPI
distribution installed, replace `examples/tutorial/acme_widgets` with the path
to your own regular package directory.

## Choose a source package

The source argument names one regular Python package directory, not its parent
directory and not an import string. It must contain `__init__.py`.

This repository includes a suitable package at
`examples/tutorial/acme_widgets`:

```text
acme_widgets/
├── __init__.py
├── catalog.py
├── formatting.py
├── models.py
└── renderers/
    ├── __init__.py
    └── html.py
```

## Build a site

Run the compiler from the repository root:

```console
pyinc-docs build examples/tutorial/acme_widgets \
  -o site \
  --state-dir .pyinc-docs \
  --title "Acme Widgets API" \
  --stats
```

On success, `site/` contains `index.html`, `symbols.json`, fixed assets, and one
HTML page per discovered module. Files and JSON records are ordered
deterministically, so the same inputs produce the same bytes on every supported
platform.

The state directory is separate from the output directory. A generated site
can therefore be copied, archived, or deployed without carrying a cache or an
action ledger.

## Preview changes

`plan` performs the same discovery, decoding, parsing, linking, rendering, and
collision validation as `build`, but it does not modify site files:

```console
pyinc-docs plan examples/tutorial/acme_widgets \
  -o site \
  --title "Acme Widgets API" \
  --stats
```

The reported action categories are `created`, `updated`, `repaired`, `deleted`,
and `unchanged`. A repair means a generated path was changed outside the
compiler even though the desired bytes did not change.

## Inspect incremental work

Ask for the recorded decision graph behind one module:

```console
pyinc-docs explain examples/tutorial/acme_widgets acme_widgets.models
```

The decisions to look for are:

- `executed`: the query ran and produced a changed value;
- `backdated`: the query ran but produced the same semantic value;
- `reused`: the cached value was still valid and the query did not run.

Timings are useful diagnostics, but decisions and output bytes define
incremental correctness.

## Watch for edits

```console
pyinc-docs watch examples/tutorial/acme_widgets \
  -o site \
  --interval-ms 250 \
  --debounce-ms 150 \
  --stats
```

The watcher polls portable SHA-256 snapshots, coalesces a burst of edits, and
keeps one database alive. A failed compilation prints the error, preserves the
site and checkpoint, and continues watching. Press Ctrl-C to exit cleanly.

## Recover disk space

```console
pyinc-docs cache clean --state-dir .pyinc-docs
```

Cleanup validates that the target has a pyinc-docs marker, is not a symlink,
and does not resolve to a suspicious location before removing it.
