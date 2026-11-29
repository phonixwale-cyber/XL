from __future__ import annotations

import html
import re

TG_MESSAGE_LIMIT = 4096
TG_CAPTION_LIMIT = 1024

_LINK_RE = re.compile(r"^(https?://[^\s/$.?#][^\s]*|(?:https?://)?t\.me/[A-Za-z0-9_+/\-?=&%.]+|@[A-Za-z0-9_]{4,32})$")


def esc(value: object) -> str:
    return html.escape("" if value is None else str(value), quote=False)


def truncate(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: max(limit - 1, 0)] + "…"


def split_message(text: str, limit: int = TG_MESSAGE_LIMIT) -> list[str]:
    """Split long text on line boundaries so each chunk fits Telegram's limit."""
    if len(text) <= limit:
        return [text]
    chunks: list[str] = []
    current = ""
    for line in text.split("\n"):
        while len(line) > limit:
            if current:
                chunks.append(current)
                current = ""
            chunks.append(line[:limit])
            line = line[limit:]
        candidate = f"{current}\n{line}" if current else line
        if len(candidate) > limit:
            chunks.append(current)
            current = line
        else:
            current = candidate
    if current:
        chunks.append(current)
    return chunks


def validate_link(link: str) -> bool:
    """http(s) URL, t.me link or @username; no spaces; at most 500 chars."""
    if not link or len(link) > 500 or any(ch.isspace() for ch in link):
        return False
    return bool(_LINK_RE.match(link))
