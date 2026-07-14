"""Core widget types."""

__all__ = ("Widget",)


class Widget:
    """A named widget with a display priority."""

    def __init__(self, name: str, priority: int = 0) -> None:
        """Create a widget from a name and optional display priority."""
        self.name = self.normalize_name(name)
        self.priority = priority

    @property
    def label(self) -> str:
        """Return the human-readable widget label."""
        return f"{self.name} (priority {self.priority})"

    def renamed(self, name: str) -> "Widget":
        """Return a copy of this widget with a different name."""
        return Widget(name, self.priority)

    @classmethod
    def from_label(cls, label: str) -> "Widget":
        """Create a widget from the text before the first parenthesis."""
        name, _, _details = label.partition("(")
        return cls(name.rstrip())

    @staticmethod
    def normalize_name(name: str) -> str:
        """Collapse surrounding whitespace in a widget name."""
        return " ".join(name.split())
