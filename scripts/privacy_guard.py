"""Outbound privacy guard blocking off-wiki identities, local paths and forge links.

This module inspects text destined for public Wikimedia edits and uploads
(article/talk wikitext, edit summaries, file descriptions, upload comments and
metadata) before any network write occurs. Error messages intentionally omit
private blocklist values so blocked identifiers are never echoed into logs.
"""
from __future__ import annotations

import getpass
import os
from pathlib import Path
import re
from typing import Iterable

DEFAULT_BLOCKLIST = Path.home() / ".config/wikisource-publish/privacy-blocklist.txt"
BLOCKLIST_ENV = "WIKISOURCE_PRIVACY_BLOCKLIST"

_GENERIC_OS_USERS = frozenset(
    {
        "admin",
        "administrator",
        "codespace",
        "default",
        "docker",
        "guest",
        "nobody",
        "node",
        "root",
        "runner",
        "ubuntu",
        "user",
        "vscode",
    }
)

_LOCAL_HOME_PATH_RE = re.compile(
    r"(?:(?<![A-Za-z0-9._-])/(?:home|Users)/[A-Za-z0-9._-]+(?:/|$|\s))"
    r"|(?:(?<![A-Za-z0-9_])[A-Za-z]:\\Users\\[A-Za-z0-9._-]+(?:\\|$|\s))",
    re.IGNORECASE,
)

_OFFWIKI_FORGE_URL_RE = re.compile(
    r"https?://(?:www\.)?(?:github\.com|gitlab\.com|codeberg\.org|huggingface\.co)/",
    re.IGNORECASE,
)


class PrivacyViolationError(ValueError):
    """Raised when outbound Wikimedia text contains a blocked off-wiki identifier."""

    def __init__(self, field: str, reason: str, message: str | None = None):
        self.field = field
        self.reason = reason
        super().__init__(
            message
            or (
                f"Outbound Wikimedia content blocked in {field!r} ({reason}); "
                "remove off-wiki usernames, local filesystem paths, and off-wiki repository/issue URLs."
            )
        )


def _ascii_identifier_pattern(token: str) -> re.Pattern[str]:
    escaped = re.escape(token)
    if re.fullmatch(r"[A-Za-z0-9_.-]+", token):
        return re.compile(rf"(?<![A-Za-z0-9_]){escaped}(?![A-Za-z0-9_])", re.IGNORECASE)
    return re.compile(escaped, re.IGNORECASE)


def _local_os_usernames() -> set[str]:
    candidates: set[str] = set()
    try:
        candidates.add(getpass.getuser())
    except Exception:
        pass
    for key in ("USER", "LOGNAME", "USERNAME"):
        val = os.environ.get(key, "").strip()
        if val:
            candidates.add(val)
    try:
        home_name = Path.home().name.strip()
        if home_name:
            candidates.add(home_name)
    except Exception:
        pass
    return {
        name
        for name in candidates
        if len(name) >= 4 and name.casefold() not in _GENERIC_OS_USERS
    }


def load_private_blocklist(path: str | Path | None = None) -> list[str]:
    """Load optional machine-local forbidden identifiers (one per line, # comments ignored)."""
    raw_env = os.environ.get(BLOCKLIST_ENV)
    target = Path(path) if path is not None else (Path(raw_env) if raw_env else DEFAULT_BLOCKLIST)
    target = target.expanduser()
    if not target.is_file():
        return []
    entries: list[str] = []
    for line in target.read_text(encoding="utf-8").splitlines():
        item = line.strip()
        if not item or item.startswith("#"):
            continue
        entries.append(item)
    return entries


def check_outbound_text(
    text: str | None,
    *,
    field: str,
    allowed_wiki_user: str | None = None,
    disallow_forge_urls: bool = False,
    blocklist_path: str | Path | None = None,
    extra_blocked: Iterable[str] = (),
) -> None:
    """Validate that ``text`` leaks no local paths, off-wiki handles or blocked strings."""
    if not text:
        return
    if _LOCAL_HOME_PATH_RE.search(text):
        raise PrivacyViolationError(field, "local-home-path")
    if disallow_forge_urls and _OFFWIKI_FORGE_URL_RE.search(text):
        raise PrivacyViolationError(field, "offwiki-forge-url")

    allowed = allowed_wiki_user.split("@", 1)[0].strip().casefold() if isinstance(allowed_wiki_user, str) else ""

    for token in load_private_blocklist(blocklist_path):
        if _ascii_identifier_pattern(token).search(text):
            raise PrivacyViolationError(field, "private-blocklist")

    for token in extra_blocked:
        clean = token.strip()
        if clean and _ascii_identifier_pattern(clean).search(text):
            raise PrivacyViolationError(field, "private-blocklist")

    for os_user in _local_os_usernames():
        if allowed and os_user.casefold() == allowed:
            continue
        if _ascii_identifier_pattern(os_user).search(text):
            raise PrivacyViolationError(field, "local-os-username")


def check_outbound_mapping(
    fields: dict[str, str | None],
    *,
    allowed_wiki_user: str | None = None,
    forge_url_fields: Iterable[str] = (),
    blocklist_path: str | Path | None = None,
) -> None:
    """Check a mapping of named outbound fields and raise on the first privacy violation."""
    forge_set = set(forge_url_fields)
    for field_name, value in fields.items():
        check_outbound_text(
            value,
            field=field_name,
            allowed_wiki_user=allowed_wiki_user,
            disallow_forge_urls=field_name in forge_set,
            blocklist_path=blocklist_path,
        )
