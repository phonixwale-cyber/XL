"""Localized texts. All user-facing strings live in per-language modules (``en.py``).

``t(key, **kwargs)`` HTML-escapes every plain ``str`` argument, so user-supplied values
(names, links, ticket messages) are always safe. Pre-built HTML must be wrapped in ``Html``.
"""

from __future__ import annotations

import html
from typing import Any

from app.bot.texts import en

LANGUAGES: dict[str, dict[str, str]] = {"en": en.TEXTS}
DEFAULT_LANGUAGE = "en"


class Html(str):
    """Marks a string as already-safe HTML (not escaped by ``t``)."""

    __slots__ = ()


def _prepare(value: Any) -> Any:
    if isinstance(value, Html):
        return str(value)
    if isinstance(value, str):
        return html.escape(value, quote=False)
    return value


def t(key: str, lang: str = DEFAULT_LANGUAGE, **kwargs: Any) -> str:
    table = LANGUAGES.get(lang) or LANGUAGES[DEFAULT_LANGUAGE]
    template = table.get(key) or LANGUAGES[DEFAULT_LANGUAGE][key]
    if not kwargs:
        return template
    return template.format(**{k: _prepare(v) for k, v in kwargs.items()})


def button(key: str, lang: str = DEFAULT_LANGUAGE) -> str:
    return t(key, lang)


def all_labels(key: str) -> set[str]:
    """Every translation of a button label (for matching reply-keyboard presses)."""
    return {table[key] for table in LANGUAGES.values() if key in table}
