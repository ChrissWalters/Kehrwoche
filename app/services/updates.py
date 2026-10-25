"""Is a newer release out? Only when the operator asked for the question.

Two promises hold this together. **Off by default:** without `UPDATE_CHECK` nothing here
ever runs, and no task exists that could reach the network. **Never in a request:** the
scheduler asks once a day and remembers what it heard; an endpoint only ever reads that
memory. So nobody waits for a stranger's server while opening a screen.

What leaves the instance: one HTTPS request carrying no data of its own. The other side
learns an IP address and a user agent. Nothing about the household, the people in it or
what they do is sent, because none of it is part of the question.
"""

from __future__ import annotations

import json
import logging
import re
import urllib.error
import urllib.request
from dataclasses import dataclass

from app import __version__
from app.config import Settings

logger = logging.getLogger(__name__)

#: Once a day. A release is not news that gets stale in an hour.
CHECK_INTERVAL_SECONDS = 24 * 60 * 60
#: Short on purpose: a slow answer is the same as no answer here.
REQUEST_TIMEOUT_SECONDS = 10


@dataclass(frozen=True)
class Release:
    """A published version and where to read about it."""

    version: str
    url: str


#: What the last successful check found. Deliberately only in memory: a restart asks
#: again, and there is nothing here worth a column in the database.
_latest: Release | None = None


def forget() -> None:
    """Drop what was remembered — used by the tests."""
    global _latest  # noqa: PLW0603 — one module-level cache, like the locale catalogues
    _latest = None


def version_numbers(value: str) -> tuple[int, ...]:
    """``v1.10.0`` becomes ``(1, 10, 0)``.

    Versions are compared as numbers, never as text: as text, ``"1.10.0" > "1.9.0"`` is
    **false**, because "1" sorts before "9". Anything after the numbers — a ``-rc1``, a
    build suffix — is cut off rather than guessed at.
    """
    numbers: list[int] = []
    for part in re.split(r"[.+-]", value.strip().lstrip("vV")):
        if not part.isdigit():
            break
        numbers.append(int(part))
    return tuple(numbers)


def is_newer(candidate: str, running: str) -> bool:
    """Is ``candidate`` a later version than ``running``?"""
    theirs = version_numbers(candidate)
    return bool(theirs) and theirs > version_numbers(running)


def fetch_latest(settings: Settings) -> Release | None:
    """Ask the configured address for the newest release, or give up quietly.

    Every way this can fail — no network, a timeout, a rate limit, an answer in a shape
    nobody expected — ends in ``None`` and a log line. An update check that breaks a
    household instance would be worse than no update check.
    """
    request = urllib.request.Request(  # noqa: S310 — address comes from the configuration
        settings.update_check_url,
        headers={"Accept": "application/vnd.github+json", "User-Agent": f"Kehrwoche/{__version__}"},
    )
    try:
        with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:  # noqa: S310
            payload = json.load(response)
    except (urllib.error.URLError, OSError, ValueError) as error:
        logger.info("update check: no usable answer from %s (%s)", settings.update_check_url, error)
        return None

    tag = payload.get("tag_name") if isinstance(payload, dict) else None
    if not isinstance(tag, str) or not version_numbers(tag):
        logger.info("update check: the answer carried no version")
        return None

    url = payload.get("html_url")
    return Release(version=tag.strip().lstrip("vV"), url=url if isinstance(url, str) else "")


def refresh(settings: Settings) -> Release | None:
    """Ask once and remember the answer. For the scheduler, not for a request.

    A failed check keeps the previous answer rather than forgetting it: a dropped
    connection is no reason to claim there is nothing new.
    """
    global _latest  # noqa: PLW0603 — see `forget`
    release = fetch_latest(settings)
    if release is not None:
        _latest = release
    return _latest


def newer_release(running: str = __version__) -> Release | None:
    """The remembered release, if it is newer than what is running. Touches no network."""
    if _latest is None or not is_newer(_latest.version, running):
        return None
    return _latest
