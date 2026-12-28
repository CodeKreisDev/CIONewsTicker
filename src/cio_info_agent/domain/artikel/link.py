"""Validation for an article link shown in a briefing."""

from urllib.parse import urlsplit


def ist_gueltiger_artikel_link(link: str) -> bool:
    if not link or len(link) > 1024 or any(c.isspace() or c == "\\" for c in link):
        return False
    try:
        url = urlsplit(link)
        return (
            url.scheme in ("http", "https")
            and bool(url.hostname)
            and url.username is None
            and url.password is None
            and (url.port is None or 1 <= url.port <= 65535)
        )
    except ValueError:
        return False
