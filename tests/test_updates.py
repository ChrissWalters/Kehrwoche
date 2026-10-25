"""The update check: off by default, never in a request, and honest about versions."""

from __future__ import annotations

import io
import json
import urllib.error
from typing import Any

import pytest
from httpx import AsyncClient

from app import __version__
from app.config import Settings
from app.main import API_PREFIX
from app.services import updates
from tests.test_household import sign_up


@pytest.fixture(autouse=True)
def _forget_what_was_heard() -> None:
    """Each test starts without a remembered release."""
    updates.forget()


def answer(payload: dict[str, Any]) -> Any:
    """Something `urlopen` can be replaced with, returning one prepared answer."""

    class Answer(io.BytesIO):
        def __enter__(self) -> Answer:
            return self

        def __exit__(self, *_: object) -> None:
            self.close()

    return lambda *_, **__: Answer(json.dumps(payload).encode())


# --- Comparing versions ---------------------------------------------------------------


def test_a_version_becomes_numbers() -> None:
    assert updates.version_numbers("v1.10.0") == (1, 10, 0)
    assert updates.version_numbers("1.0.1") == (1, 0, 1)
    assert updates.version_numbers("2.0.0-rc1") == (2, 0, 0)
    assert updates.version_numbers("not a version") == ()


def test_ten_comes_after_nine() -> None:
    """The trap this exists for: as text, "1.10.0" sorts *before* "1.9.0"."""
    assert "1.10.0" < "1.9.0", "the string comparison really is the wrong way round"

    assert updates.is_newer("1.10.0", "1.9.0") is True
    assert updates.is_newer("1.9.0", "1.10.0") is False


def test_the_same_version_is_not_newer() -> None:
    assert updates.is_newer(__version__, __version__) is False
    assert updates.is_newer("1.0.0", "1.0.1") is False
    assert updates.is_newer("nonsense", "1.0.0") is False


# --- Asking, and failing to ask -------------------------------------------------------


def test_a_release_is_read_from_the_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        answer({"tag_name": "v9.9.9", "html_url": "https://example.org/r/9.9.9"}),
    )

    release = updates.refresh(Settings())

    assert release is not None
    assert release.version == "9.9.9"
    assert release.url == "https://example.org/r/9.9.9"


def test_an_answer_without_a_version_is_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(urllib.request, "urlopen", answer({"message": "rate limit exceeded"}))

    assert updates.refresh(Settings()) is None


def test_no_answer_at_all_is_not_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """No network, a timeout, a refused connection — all the same, all harmless."""

    def refuse(*_: object, **__: object) -> None:
        raise urllib.error.URLError("no route to host")

    monkeypatch.setattr(urllib.request, "urlopen", refuse)

    assert updates.refresh(Settings()) is None


def test_a_failed_check_keeps_what_was_known(monkeypatch: pytest.MonkeyPatch) -> None:
    """A dropped connection is no reason to claim there is nothing new."""
    monkeypatch.setattr(urllib.request, "urlopen", answer({"tag_name": "v9.9.9"}))
    updates.refresh(Settings())

    def refuse(*_: object, **__: object) -> None:
        raise urllib.error.URLError("gone")

    monkeypatch.setattr(urllib.request, "urlopen", refuse)

    assert updates.refresh(Settings()) is not None
    assert updates.newer_release().version == "9.9.9"


# --- The endpoint ---------------------------------------------------------------------


async def test_the_version_needs_a_session(client: AsyncClient) -> None:
    """`/meta` answers without one. "This instance is out of date" must not."""
    response = await client.get(f"{API_PREFIX}/update")

    assert response.status_code == 401


async def test_a_signed_in_person_sees_the_running_version(client: AsyncClient) -> None:
    await sign_up(client)

    response = await client.get(f"{API_PREFIX}/update")

    assert response.status_code == 200
    assert response.json() == {"version": __version__, "newer_version": None, "release_url": None}


async def test_every_member_sees_it_not_only_admins(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Updating is the operator's job, and that is nobody's role in here."""
    await sign_up(client, "bea@example.org")
    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        answer({"tag_name": "v99.0.0", "html_url": "https://example.org/r/99"}),
    )
    updates.refresh(Settings())

    body = (await client.get(f"{API_PREFIX}/update")).json()

    assert body["newer_version"] == "99.0.0"
    assert body["release_url"] == "https://example.org/r/99"


async def test_an_older_release_is_not_reported(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    await sign_up(client)
    monkeypatch.setattr(urllib.request, "urlopen", answer({"tag_name": "v0.0.1"}))
    updates.refresh(Settings())

    assert (await client.get(f"{API_PREFIX}/update")).json()["newer_version"] is None


async def test_the_endpoint_never_reaches_the_network(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The scheduler asks; a request only reads what was remembered."""
    await sign_up(client)

    def explode(*_: object, **__: object) -> None:
        raise AssertionError("a request must not ask anybody anything")

    monkeypatch.setattr(urllib.request, "urlopen", explode)

    assert (await client.get(f"{API_PREFIX}/update")).status_code == 200


# --- Switched off means switched off --------------------------------------------------


def test_the_check_is_off_by_default() -> None:
    assert Settings().update_check is False


@pytest.mark.parametrize("enabled", [False, True])
async def test_the_task_exists_only_when_the_check_is_on(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch, enabled: bool
) -> None:
    """Not "it asks and throws the answer away" — with the check off the task is absent.

    That is the strongest form the promise can take: no running code that could reach the
    network, rather than code that promises not to.
    """
    import asyncio

    from app.main import create_app, lifespan

    watching: list[bool] = []

    async def watch_spy(*_: object, **__: object) -> None:
        watching.append(True)
        await asyncio.sleep(0)

    async def scheduler_spy(*_: object, **__: object) -> None:
        await asyncio.sleep(0)

    monkeypatch.setattr("app.main.watch_for_updates", watch_spy)
    monkeypatch.setattr("app.main.run_scheduler", scheduler_spy)

    app = create_app(
        Settings(
            update_check=enabled,
            tls_mode="off",
            data_dir=tmp_path,
            database_url=f"sqlite+pysqlite:///{tmp_path / 'kehrwoche.db'}",
        )
    )
    async with lifespan(app):
        await asyncio.sleep(0)

    assert watching == ([True] if enabled else [])
