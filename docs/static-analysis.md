# Static-Analysis Contract

`pyinc-docs` reads source and never imports the package it documents. This
keeps builds deterministic and makes documentation possible even when a target
package has unavailable platform dependencies or runtime side effects.

## Source tree

`SOURCE` must resolve to one directory whose name is a portable ASCII Python
identifier and which contains a regular `__init__.py` file. Every traversed
subdirectory that contributes modules must also contain `__init__.py`.

The compiler:

- discovers `.py` files recursively in regular packages;
- ignores `__pycache__` directories;
- decodes source according to PEP 263;
- assigns one fully qualified module identity to each source file;
- sorts directory entries and diagnostics deterministically;
- rejects symlinks anywhere in the source tree;
- rejects namespace-package gaps, duplicate identities, unsafe names, and
  paths that escape the selected source root.

Files other than Python source do not contribute to the API model.

## Public modules and symbols

A module is included even if it has no public symbols, because its module
docstring is part of the package reference.

One top-level assignment of a list or tuple of string literals to `__all__`
defines the public names. Multiple assignments, augmented assignments, calls,
comprehensions, unpacking, or non-string values are dynamic shapes. A dynamic
shape emits a warning and falls back to public top-level functions and classes
whose names do not begin with `_`.

With a valid static `__all__`, an explicitly imported local name can be a
re-export. Names that cannot be resolved still appear as deterministic warnings;
the compiler does not guess or execute import machinery.

## Documented members

The extracted model includes:

- module docstrings;
- top-level functions and classes;
- class constructors;
- public instance methods;
- methods decorated with `staticmethod` or `classmethod`;
- properties;
- source-level signatures and annotations.

Private class members are excluded except for `__init__`. A static module
`__all__` may expose a private top-level function or class, but it cannot expose
a private member inside that class. Inherited members are outside the 0.1 contract.
Implementation statements and source coordinates do not cross successful
cached API boundaries.

Docstrings are normalized into paragraphs, HTML-escaped, and rendered as plain
text. Markdown and reStructuredText syntax has no special meaning. This avoids
an extra parser dependency and keeps untrusted docstrings from injecting HTML.

## Signatures

Signatures preserve the information visible in the source declaration:
positional-only markers, keyword-only markers, defaults, variadic parameters,
return annotations, and asynchronous function identity. Constructor display is
derived from the class's own constructor rather than inherited runtime state.

The compiler does not evaluate annotations or defaults. It renders their static
form deterministically.

## Annotation links

A link target can be resolved when it is:

1. a public symbol in the same module; or
2. a symbol reached through one explicit local import in that module.

Imports inside `if TYPE_CHECKING:` participate in link resolution. Aliases are
resolved from the local name. Explicit local re-exports named by a supported
`__all__` assignment participate in the package surface.

The compiler does not follow wildcard imports, execute import hooks, recursively
walk export chains, or link external packages. Those annotation fragments stay
plain text. An unresolved link must never change the annotation's displayed
text.

## Diagnostics and output safety

Unsupported but safe static-analysis shapes produce warnings and the documented
fallback. A source-decoding failure, syntax failure, unsafe path, duplicate
module identity, or generated-output collision blocks the complete
reconciliation.

Validation finishes before any site path or successful checkpoint is changed.
The prior valid generated tree therefore remains usable after a bad edit.
