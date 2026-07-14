"""Safe HTML rendering for tutorial widgets."""

from html import escape

from acme_widgets.models import Widget

__all__ = ("render_widget",)


def render_widget(widget: Widget) -> str:
    """Render a widget as an escaped <article> fragment."""
    return f'<article class="widget">{escape(widget.label)}</article>'
