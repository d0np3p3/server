"""Tests for offering the community firmware to Squeezebox Radio, Touch and Controller devices."""

from __future__ import annotations

import hashlib
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Self
from unittest.mock import MagicMock

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from music_assistant.providers.squeezelite import browselibrary as bl
from music_assistant.providers.squeezelite import firmware as fw

BETA = fw.REPOSITORIES[fw.CHANNEL_BETA]
IMAGE = b"firmware image " * 100
VERSION_FILE = "9.0.2 r17160\nroot@poky Tue Nov 3 14:28:46 EST 2026\n"


class _Reply:
    """A reply whose body arrives in small chunks."""

    def __init__(self, body: bytes, status: int = 200) -> None:
        self.content = SimpleNamespace(iter_chunked=self._chunks)
        self.status = status
        self.url = "https://example.invalid/file"
        self._body = body

    async def _chunks(self, _size: int) -> AsyncIterator[bytes]:
        for start in range(0, len(self._body), 100):
            yield self._body[start : start + 100]

    def raise_for_status(self) -> None:
        if self.status >= 400:
            raise aiohttp.ClientResponseError(MagicMock(), (), status=self.status)

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *_args: object) -> None:
        return None


def _mass(tmp_path: Path, files: dict[str, bytes]) -> Any:
    """Return a mass whose web client serves the given files of the beta repository."""
    mass = MagicMock()
    mass.cache_path = str(tmp_path)

    def get(url: str, **_kwargs: Any) -> _Reply:
        name = url.removeprefix(BETA)
        return _Reply(files[name]) if name in files else _Reply(b"", 404)

    mass.http_session.get = MagicMock(side_effect=get)
    return mass


def _repository(image: bytes = IMAGE, sha: str | None = None) -> dict[str, bytes]:
    checksum = sha or hashlib.sha1(image).hexdigest()
    return {
        "baby.version": VERSION_FILE.encode(),
        "baby_9.0.2_r17160.bin": image,
        "baby_9.0.2_r17160.bin.sha": f"{checksum}  baby_9.0.2_r17160.bin\n".encode(),
    }


def _ready(store: fw.FirmwareStore, tmp_path: Path) -> fw.Firmware:
    path = tmp_path / "baby_9.0.2_r17160.bin"
    path.write_bytes(IMAGE)
    firmware = fw.Firmware("baby", "9.0.2", 17160, path)
    store._ready["baby"] = firmware
    return firmware


@pytest.mark.parametrize(
    ("current", "expected"),
    [
        ("9.0.1 r17084", True),  # another version
        ("9.0.2 r17146", True),  # an older revision
        ("9.0.2 r17160", False),  # the same
        ("9.0.2 r17200", False),  # a newer revision of the same version is kept
        ("garbage", False),
    ],
)
def test_a_device_needs_the_firmware_as_lyrion_decides_it(current: str, expected: bool) -> None:
    """Another version, or an older revision of the same one (Slim/Utils/Firmware.pm need_upgrade)."""
    firmware = fw.Firmware("baby", "9.0.2", 17160, Path("baby_9.0.2_r17160.bin"))
    assert fw.needs_upgrade(current, firmware) is expected


def test_the_setting_is_off_unless_a_channel_is_chosen(tmp_path: Path) -> None:
    """Anything that is not stable or beta offers nothing."""
    assert not fw.FirmwareStore(_mass(tmp_path, {}), "off").enabled
    assert not fw.FirmwareStore(_mass(tmp_path, {}), "nonsense").enabled
    assert fw.FirmwareStore(_mass(tmp_path, {}), "beta").enabled


async def test_a_device_is_offered_the_firmware_once_it_is_fetched(tmp_path: Path) -> None:
    """The first question starts the fetch; the device sees the firmware the next time it asks."""
    mass = _mass(tmp_path, _repository())
    mass.create_task = MagicMock(side_effect=lambda coro: coro.close())
    store = fw.FirmwareStore(mass, fw.CHANNEL_BETA)
    assert store.answer("baby", "9.0.1 r17084") == {"firmwareUpgrade": 0}
    mass.create_task.assert_called_once()
    await store.fetch("baby")
    path = tmp_path / fw.CACHE_FOLDER / "beta" / "baby_9.0.2_r17160.bin"
    assert path.read_bytes() == IMAGE
    assert store.answer("baby", "9.0.1 r17084") == {
        "firmwareUpgrade": 1,
        "relativeFirmwareUrl": "/firmware/baby_9.0.2_r17160.bin",
    }
    assert store.answer("baby", "9.0.2 r17160")["firmwareUpgrade"] == 0


async def test_a_firmware_whose_checksum_does_not_match_is_not_offered(tmp_path: Path) -> None:
    """A damaged download is never handed to a device."""
    store = fw.FirmwareStore(_mass(tmp_path, _repository(sha="0" * 40)), fw.CHANNEL_BETA)
    await store.fetch("baby")
    assert store._ready == {}
    assert not (tmp_path / fw.CACHE_FOLDER / "beta" / "baby_9.0.2_r17160.bin").exists()


async def test_an_unreachable_repository_offers_nothing(tmp_path: Path) -> None:
    """The failure is logged and the next question tries again."""
    store = fw.FirmwareStore(_mass(tmp_path, {}), fw.CHANNEL_BETA)
    await store.fetch("baby")
    assert store._ready == {}


async def test_a_newer_firmware_replaces_the_older_one(tmp_path: Path) -> None:
    """Only the newest firmware of a machine is kept."""
    folder = tmp_path / fw.CACHE_FOLDER / "beta"
    folder.mkdir(parents=True)
    (folder / "baby_9.0.2_r17146.bin").write_bytes(b"old")
    store = fw.FirmwareStore(_mass(tmp_path, _repository()), fw.CHANNEL_BETA)
    await store.setup()
    assert store._ready["baby"].revision == 17146
    await store.fetch("baby")
    assert store._ready["baby"].revision == 17160
    assert [p.name for p in folder.glob("*.bin")] == ["baby_9.0.2_r17160.bin"]


async def test_turning_the_setting_off_removes_the_fetched_firmware(tmp_path: Path) -> None:
    """As Lyrion's plugin deletes its downloads."""
    folder = tmp_path / fw.CACHE_FOLDER / "stable"
    folder.mkdir(parents=True)
    (folder / "baby_9.0.1_r17084.bin").write_bytes(b"x")
    await fw.FirmwareStore(_mass(tmp_path, {}), fw.CHANNEL_OFF).setup()
    assert not (tmp_path / fw.CACHE_FOLDER).exists()


def test_other_machines_are_offered_nothing(tmp_path: Path) -> None:
    """Only the Radio, Touch and Controller have community firmware."""
    mass = _mass(tmp_path, {})
    store = fw.FirmwareStore(mass, fw.CHANNEL_BETA)
    assert store.answer("squeezeplay", "9.0.2 r17160") == {"firmwareUpgrade": 0}
    mass.create_task.assert_not_called()


async def test_the_device_fetches_the_firmware_from_the_server(tmp_path: Path) -> None:
    """The file is served at /firmware/<name>, and nothing else is."""
    store = fw.FirmwareStore(_mass(tmp_path, {}), fw.CHANNEL_BETA)
    _ready(store, tmp_path)
    app = web.Application()
    for route, handler in store.routes().items():
        app.router.add_get(route, handler)
    async with TestServer(app) as server, aiohttp.ClientSession() as session:
        async with session.get(server.make_url("/firmware/baby_9.0.2_r17160.bin")) as reply:
            assert reply.status == 200
            assert await reply.read() == IMAGE
        async with session.get(server.make_url("/firmware/fab4_9.0.2_r17160.bin")) as reply:
            assert reply.status == 404


async def test_the_firmwareupgrade_query_is_answered_when_the_setting_is_on(tmp_path: Path) -> None:
    """With community firmware on, the provider answers; off, the built-in does."""
    store = fw.FirmwareStore(_mass(tmp_path, {}), fw.CHANNEL_BETA)
    store.mass.create_task = MagicMock(side_effect=lambda coro: coro.close())
    _ready(store, tmp_path)
    handler: Any = bl.BrowseLibraryHandler.__new__(bl.BrowseLibraryHandler)
    handler.mass = MagicMock()
    handler.provider = SimpleNamespace(firmware=store, slimproto=SimpleNamespace(cli=MagicMock()))
    query = SimpleNamespace(
        command="firmwareupgrade",
        player_id=None,
        args=[],
        kwargs={"firmwareVersion": "9.0.1 r17084", "machine": "baby", "subscribe": 0},
    )
    answer = await handler._dispatch(query)
    assert answer["relativeFirmwareUrl"] == "/firmware/baby_9.0.2_r17160.bin"
    handler.provider.firmware = fw.FirmwareStore(store.mass, fw.CHANNEL_OFF)
    with pytest.raises(NotImplementedError):
        await handler._dispatch(query)
