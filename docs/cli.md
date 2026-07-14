# Command-Line Reference

## `build`

```text
pyinc-docs build SOURCE [-o site] [--state-dir .pyinc-docs]
                 [--title TITLE] [--stats]
```

Compile and validate the complete desired site, then reconcile it with the
output directory. Reconciliation is atomic per file and deletes only paths
owned by the action ledger for that resolved output root.

## `plan`

```text
pyinc-docs plan SOURCE [-o site] [--state-dir .pyinc-docs]
                [--title TITLE] [--stats]
```

Run the identical compiler and validation pipeline as `build`, report the
reconciliation result, and leave the output tree unchanged.

## `watch`

```text
pyinc-docs watch SOURCE [-o site] [--state-dir .pyinc-docs] [--title TITLE]
                 [--interval-ms 250] [--debounce-ms 150] [--stats]
```

Build once, poll the source tree, and reconcile after a settled edit. The poll
interval must be positive; the debounce interval may be zero. Failures preserve
the last valid output and checkpoint and do not stop the watcher. Ctrl-C exits
with success.

## `explain`

```text
pyinc-docs explain SOURCE MODULE [--state-dir .pyinc-docs] [--title TITLE]
```

Print the incremental dependency and decision information relevant to one
discovered module. `MODULE` is its fully qualified identity, such as
`acme_widgets.models`, not a path.

## `cache clean`

```text
pyinc-docs cache clean [--state-dir .pyinc-docs]
```

Remove only a validated pyinc-docs state directory. The command refuses
symlinked targets, filesystem roots, user-home roots, missing ownership markers,
and other suspicious paths.

## Global version

```text
pyinc-docs --version
```

Print the distribution name and version.

## Shared arguments

| Argument | Meaning |
|---|---|
| `SOURCE` | One regular Python package directory containing `__init__.py`. |
| `-o`, `--output` | Generated-site root. Default: `site`. |
| `--state-dir` | Durable cache and action-ledger root. Default: `.pyinc-docs`. |
| `--title` | Site title. The implementation supplies a stable default when omitted. |
| `--stats` | Print query decisions and action-category counts after the operation. |

Relative paths are resolved from the process working directory before cache and
ledger keys are derived. The output root and state root must remain distinct and
must not create unsafe overlap with the source tree.

## Diagnostics

Warnings describe supported fallbacks such as a dynamic `__all__`, an
unsupported re-export, or unusable cache state. Compiler warnings are sorted so
repeated runs produce stable output.

Encoding errors, syntax errors, unsafe paths, duplicate module identities,
namespace gaps, source symlinks, and output collisions are errors. The compiler
reports a deterministic diagnostic and returns without reconciling the site.

## Exit codes

| Code | Meaning |
|---:|---|
| `0` | The command completed successfully. |
| `1` | Compilation or an operational action failed. |
| `2` | Command-line usage was invalid. |
