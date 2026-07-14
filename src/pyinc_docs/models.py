"""Tuple payloads shared by the compiler query stages."""

from __future__ import annotations

from typing import TypeAlias

# Directory entry name and kind (file, directory, symlink, or other).
EntryPayload: TypeAlias = tuple[str, str]
# Status of the path itself, then its entries. Status is directory, file,
# symlink, other, or missing.
DirectoryPayload: TypeAlias = tuple[str, tuple[EntryPayload, ...]]

# Import binding, form, target module, imported name, and type-only flag. An
# empty imported name denotes ``import package.module`` rather than
# ``from ... import name``.
ImportPayload: TypeAlias = tuple[str, str, str, str, bool]

# Absolute half-open offsets and identifier-chain text of a link candidate in
# a rendered signature.
AnnotationReference: TypeAlias = tuple[int, int, str]

# name, qualified name, kind, signature, docstring, summary, annotation spans
SymbolPayload: TypeAlias = tuple[
    str,
    str,
    str,
    str,
    str,
    str,
    tuple[AnnotationReference, ...],
]

# module name, source path, is-package
ModuleRecord: TypeAlias = tuple[str, str, bool]
LayoutPayload: TypeAlias = tuple[tuple[ModuleRecord, ...], tuple[str, ...]]

# module, module docstring, summary, symbols, imports, exported names, warnings
ModuleApiPayload: TypeAlias = tuple[
    str,
    str,
    str,
    tuple[SymbolPayload, ...],
    tuple[ImportPayload, ...],
    tuple[str, ...],
    tuple[str, ...],
]

# public name, kind, direct target module, direct target name
ExportPayload: TypeAlias = tuple[str, str, str, str]
ModuleExportsPayload: TypeAlias = tuple[str, tuple[ExportPayload, ...]]
WorkspaceIndexPayload: TypeAlias = tuple[ModuleExportsPayload, ...]

# start, end, target URL within one signature
LinkPayload: TypeAlias = tuple[int, int, str]
LinkedSymbolPayload: TypeAlias = tuple[
    str,
    str,
    str,
    str,
    str,
    str,
    tuple[LinkPayload, ...],
]

# module, docstring, summary, linked symbols, warnings
LinkedModulePayload: TypeAlias = tuple[
    str,
    str,
    str,
    tuple[LinkedSymbolPayload, ...],
    tuple[str, ...],
]

OutputPayload: TypeAlias = tuple[str, bytes]
