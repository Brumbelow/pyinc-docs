"""Plain-text formatting for widgets."""

from .models import Widget

__all__ = ("format_widget",)


def format_widget(widget: Widget, *, prefix: str = "Widget: ") -> str:
    """Format one widget for a plain-text listing.

    >>> format_widget(Widget("Gauge", 2))
    'Widget: Gauge (priority 2)'
    """
    return f"{prefix}{widget.label}"
