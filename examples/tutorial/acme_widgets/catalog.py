"""Lookup helpers for widget collections."""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .models import Widget

__all__ = ("find_widget",)


def find_widget(widgets: tuple["Widget", ...], name: str) -> "Widget | None":
    """Return the first widget with a normalized matching name."""
    normalized = " ".join(name.split())
    return next((widget for widget in widgets if widget.name == normalized), None)
