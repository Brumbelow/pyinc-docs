# Documentation

`pyinc-docs` is both a useful documentation compiler and a compact example of
how to build an incremental compiler with pyinc's public API.

| Guide | Purpose |
|---|---|
| [Getting started](getting-started.md) | Install the command and generate a first site. |
| [Tutorial](tutorial.md) | Explore cross-module annotations, re-exports, and regular subpackages. |
| [CLI reference](cli.md) | Complete command, option, output, and exit-code contract. |
| [Static analysis](static-analysis.md) | Supported source trees, public API discovery, signatures, and links. |
| [Compiler pipeline](compiler-pipeline.md) | Follow the query graph, edit decisions, and action reconciliation. |
| [Cache and watch](cache-and-watch.md) | Understand generations, checkpoints, cleanup, polling, and recovery. |
| [Development](development.md) | Run tests, static checks, artifact validation, and correctness comparisons. |
| [Release](release.md) | Build, sign, publish, attach, and deploy versioned artifacts. |

The generated-file layout and CLI are public contracts for 0.1. Python modules
inside `pyinc_docs` remain 0.x APIs and may change between minor releases.
