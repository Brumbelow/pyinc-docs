"""User-facing compiler and cache failures."""

from __future__ import annotations


class PyincDocsError(Exception):
    """Base class for expected command failures."""


class CompilationError(PyincDocsError):
    """The source package cannot be compiled safely."""


class CacheError(PyincDocsError):
    """The cache state is unsafe or cannot be managed."""
