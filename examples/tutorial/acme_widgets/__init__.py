"""Small widget models and renderers used by the pyinc-docs tutorial."""

from .catalog import find_widget
from .formatting import format_widget
from .models import Widget
from .renderers.html import render_widget

__all__ = (
    "Widget",
    "find_widget",
    "format_widget",
    "render_widget",
)
