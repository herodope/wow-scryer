"""Warcraft Logs report references: a link or a bare report code."""
from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import parse_qs, urlsplit

SITE = "warcraftlogs.com"
DEFAULT_HOST = f"forever.{SITE}"      # the site that shows Forever reports
_CODE = re.compile(r"(?:a:)?[A-Za-z0-9]{16}")
_FIGHT = re.compile(r"last|[1-9][0-9]*")


class RefError(ValueError):
    pass


@dataclass(frozen=True)
class ReportRef:
    code: str
    host: str
    fight: int | str | None = None      # a fight ID, "last", or None

    @property
    def url(self) -> str:
        tail = f"#fight={self.fight}" if self.fight is not None else ""
        return f"https://{self.host}/reports/{self.code}{tail}"


def check_host(host: str) -> str:
    """The host in lower case. Only Warcraft Logs' own hosts are accepted, so a
    link or a setting can never send the access token anywhere else."""
    h = (host or "").strip().lower()
    if h != SITE and not re.fullmatch(r"[a-z0-9-]+\." + re.escape(SITE), h):
        raise RefError(f"{host!r} is not a {SITE} host")
    return h


def parse(text: str, default_host: str = DEFAULT_HOST) -> ReportRef:
    text = (text or "").strip()
    if _CODE.fullmatch(text):
        return ReportRef(text, check_host(default_host))
    url = urlsplit(text if "://" in text else f"https://{text}")
    if url.scheme not in ("http", "https"):
        raise RefError(f"{text!r} is not a report link or code")
    host = check_host(url.hostname or "")
    parts = [p for p in url.path.split("/") if p]
    if len(parts) < 2 or parts[0] != "reports" or not _CODE.fullmatch(parts[1]):
        raise RefError(f"{text!r} is not a report link: expected {host}/reports/<code>")
    fight = (parse_qs(url.fragment).get("fight") or parse_qs(url.query).get("fight") or [None])[0]
    if fight is not None and not _FIGHT.fullmatch(fight):
        raise RefError(f"fight must be a number or 'last', not {fight!r}")
    return ReportRef(parts[1], host, int(fight) if fight and fight != "last" else fight)
