"""Turning data into words someone can say aloud.

Everything the agent tells the employee must be speakable (principle 7): a
voice client may read it out. That includes adapter messages (``ActionResult``),
tool results and the prompt's context note, so these helpers serve all of them.
"""

from __future__ import annotations

from datetime import date


def field_label(name: str) -> str:
    """Speakable form of a field name: ``tshirt_size`` -> "tshirt size".

    Good enough for the POC; proper labels ("T-shirt size") would need a label
    in the field's config (see TODO.md).
    """
    return name.replace("_", " ")


def spoken_list(items: list[str], last: str = "and") -> str:
    """["a", "b", "c"] -> "a, b and c" (or "a, b or c" with ``last="or"``), as a person would say it."""
    if len(items) <= 1:
        return "".join(items)
    return f"{', '.join(items[:-1])} {last} {items[-1]}"


def spoken_fields(names: list[str]) -> str:
    """Field names as speakable text: ["tshirt_size", "visa_expiry"] -> "tshirt size and visa expiry"."""
    return spoken_list([field_label(n) for n in names])


def spoken_date(d: date) -> str:
    """'Wednesday 2 December 2026': no zero padding, reads and speaks naturally."""
    return f"{d:%A} {d.day} {d:%B %Y}"
