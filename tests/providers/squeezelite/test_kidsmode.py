"""Tests for kids mode: the kids' home menu, and switching it on and off from the device."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from music_assistant.providers.squeezelite import browselibrary as bl
from music_assistant.providers.squeezelite import browseuser, haextras, kidsmode

PLAYER = "00:04:20:aa:bb:cc"


class _Settings:
    """The player settings, as Music Assistant keeps them."""

    def __init__(self, **values: Any) -> None:
        self.values = {browseuser.CONF_BROWSE_USER: browseuser.ANONYMOUS, **values}

    def get_protocol_value(self, _player_id: str, key: str, default: Any = None) -> Any:
        return self.values.get(key, default)

    def set_protocol_value(self, _player_id: str, key: str, value: Any) -> None:
        self.values[key] = value


def _handler(settings: _Settings) -> tuple[Any, asyncio.Queue[Any]]:
    """Return a handler for one device, with the queue its menustatus pushes go to."""
    handler: Any = bl.BrowseLibraryHandler.__new__(bl.BrowseLibraryHandler)
    handler.mass = SimpleNamespace(
        config=settings,
        players=SimpleNamespace(get_player_id_of_protocol=lambda _id: None),
    )
    handler._device_languages = {}
    pushed: asyncio.Queue[Any] = asyncio.Queue()
    client = SimpleNamespace(
        player_id=PLAYER,
        client_id="c1",
        queue=pushed,
        slim_subscriptions={
            f"/c1/slim/menustatus/{PLAYER}": {
                "id": "7",
                "data": {"response": f"/c1/slim/menustatus/{PLAYER}"},
            }
        },
    )
    cli = MagicMock()
    cli._cometd_clients = {"c1": client}
    handler.provider = SimpleNamespace(
        slimproto=SimpleNamespace(get_player=lambda _id: object(), cli=cli)
    )
    return handler, pushed


def _command(command: str, *args: Any, **kwargs: Any) -> SimpleNamespace:
    return SimpleNamespace(command=command, player_id=PLAYER, args=list(args), kwargs=kwargs)


def _ids(items: list[dict[str, Any]]) -> list[str]:
    return [item["id"] for item in items]


@pytest.fixture(autouse=True)
def no_ha_extras(monkeypatch: pytest.MonkeyPatch) -> None:
    """HA Extras is not set up."""
    monkeypatch.setattr(haextras, "menu_items", AsyncMock(return_value=[]))


async def test_a_device_in_kids_mode_gets_only_the_favorites_and_the_parents_row() -> None:
    """No library, search, apps or settings."""
    handler, _ = _handler(_Settings(kids_mode=True))
    menu = await handler(_command("menu", 0, 100))
    assert _ids(menu["item_loop"]) == ["appletNowPlaying", "maKidsFavorites", "maKidsParents"]
    parents = menu["item_loop"][2]
    assert parents["input"]["allowedChars"] == "0123456789"
    assert parents["actions"]["go"]["params"] == {"pin": "__TAGGEDINPUT__"}


async def test_the_full_menu_offers_kids_mode_in_the_settings() -> None:
    """The entry that switches it on is under Settings."""
    handler, _ = _handler(_Settings())
    menu = await handler(_command("menu", 0, 100))
    entry = next(item for item in menu["item_loop"] if item["id"] == "maKidsModeOn")
    assert entry["node"] == "settings"


async def test_kids_mode_is_not_switched_on_without_a_pin() -> None:
    """Without a PIN the device could not be taken out of it on the device."""
    settings = _Settings()
    handler, pushed = _handler(settings)
    answer = await handler(_command(kidsmode.COMMAND, "lock"))
    assert answer["item_loop"][0]["text"].startswith("Set a PIN")
    assert settings.values.get(kidsmode.CONF_KIDS_MODE) is None
    assert pushed.empty()


async def test_switching_kids_mode_on_replaces_the_home_menu_at_once() -> None:
    """The entries of the full menu are removed and the kids' entries added, by menustatus pushes."""
    settings = _Settings(kids_mode_pin="1234")
    handler, pushed = _handler(settings)
    answer = await handler(_command(kidsmode.COMMAND, "lock"))
    assert settings.values[kidsmode.CONF_KIDS_MODE] is True
    assert answer["item_loop"][0]["text"] == "Kids mode is on"
    assert answer["item_loop"][0]["actions"]["go"]["nextWindow"] == "home"
    removed, added = pushed.get_nowait(), pushed.get_nowait()
    assert removed["data"][2] == "remove"
    assert {"myMusic", "maOtherRooms", "settingsSleep", "maKidsModeOn"} <= set(
        _ids(removed["data"][1])
    )
    assert "appletNowPlaying" not in _ids(removed["data"][1])
    assert added["data"][2] == "add"
    assert _ids(added["data"][1]) == ["appletNowPlaying", "maKidsFavorites", "maKidsParents"]


async def test_a_wrong_pin_keeps_kids_mode() -> None:
    """The Parents row says so and changes nothing."""
    settings = _Settings(kids_mode=True, kids_mode_pin="1234")
    handler, pushed = _handler(settings)
    answer = await handler(_command(kidsmode.COMMAND, "unlock", pin="9999"))
    assert answer["item_loop"][0]["text"] == "Wrong PIN"
    assert settings.values[kidsmode.CONF_KIDS_MODE] is True
    assert pushed.empty()


async def test_the_right_pin_brings_the_full_menu_back() -> None:
    """The kids' entries go, the full menu comes back."""
    settings = _Settings(kids_mode=True, kids_mode_pin="1234")
    handler, pushed = _handler(settings)
    answer = await handler(_command(kidsmode.COMMAND, "unlock", pin="1234"))
    assert settings.values[kidsmode.CONF_KIDS_MODE] is False
    assert answer["item_loop"][0]["text"] == "Kids mode is off"
    removed, added = pushed.get_nowait(), pushed.get_nowait()
    assert _ids(removed["data"][1]) == ["maKidsFavorites", "maKidsParents"]
    assert "myMusic" in _ids(added["data"][1])


@pytest.mark.parametrize(("typed", "opens"), [(123, True), (1230, False)])
async def test_a_pin_with_a_leading_zero_works(typed: int, opens: bool) -> None:
    """The CLI hands "0123" over as the number 123."""
    settings = _Settings(kids_mode=True, kids_mode_pin="0123")
    handler, _ = _handler(settings)
    await handler(_command(kidsmode.COMMAND, "unlock", pin=typed))
    assert settings.values[kidsmode.CONF_KIDS_MODE] is not opens
