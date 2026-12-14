"""Tests for the texts a device shows, in its own language."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

from music_assistant.providers.squeezelite import browselibrary as bl
from music_assistant.providers.squeezelite import devicetexts, sounds


def _mass(german: dict[str, str]) -> Any:
    def get_translation(
        key: str, locale: str | None, owner: str | None = None, params: list[str] | None = None
    ) -> str | None:
        assert owner == devicetexts.OWNER
        value = german.get(key) if locale == "de" else None
        return value.format(*(params or [])) if value else None

    translations = SimpleNamespace(
        available_locales={"en", "de", "pt_BR"},
        ensure_locale_loaded=AsyncMock(),
        get_translation=get_translation,
    )
    return SimpleNamespace(translations=translations)


def test_the_language_of_a_device_is_matched_to_a_locale_of_music_assistant() -> None:
    """SqueezePlay sends its locale in lowercase; a region falls back to the language."""
    available = {"en", "de", "pt_BR"}
    assert devicetexts.device_locale("de", available) == "de"
    assert devicetexts.device_locale("de-AT,de;q=0.8", available) == "de"
    assert devicetexts.device_locale("pt-br", available) == "pt_BR"
    assert devicetexts.device_locale("xx", available) is None
    assert devicetexts.device_locale("", available) is None


async def test_a_text_is_in_the_language_of_the_request_and_english_outside_it() -> None:
    """The texts of the provider and those of Music Assistant, with their placeholders."""
    mass = _mass({"device.my_music": "Eigene Musik", "device.alarm_row": "Wecker {0}: {1}"})
    async with devicetexts.speaking(mass, "de"):
        assert devicetexts.text("device.my_music") == "Eigene Musik"
        assert devicetexts.text("device.alarm_row", 1, "7:00") == "Wecker 1: 7:00"
        # not translated yet: the English text
        assert devicetexts.text("device.search") == "Search"
    mass.translations.ensure_locale_loaded.assert_awaited_once_with("de")
    assert devicetexts.text("device.my_music") == "My Music"
    assert devicetexts.text("media.folder.artists.name") == "Artists"


async def test_a_request_without_a_language_is_answered_in_english() -> None:
    """Home Assistant and the telnet CLI send none."""
    mass = _mass({"device.my_music": "Eigene Musik"})
    async with devicetexts.speaking(mass, ""):
        assert devicetexts.text("device.my_music") == "My Music"
    mass.translations.ensure_locale_loaded.assert_not_awaited()


async def test_the_home_menu_is_built_in_the_language_of_the_device() -> None:
    """My Music and its entries."""
    mass = _mass({"device.my_music": "Eigene Musik", "media.folder.albums.name": "Alben"})
    async with devicetexts.speaking(mass, "de"):
        rows = {row["id"]: row for row in bl.get_menu()["item_loop"]}
    assert rows["myMusic"]["text"] == "Eigene Musik"
    assert rows["myMusicAlbums"]["text"] == "Alben"
    assert rows["myMusicAlbums"]["homeMenuText"] == "Browse Albums"


def test_every_sound_has_a_text_with_its_english_title() -> None:
    """Each sound of Sounds & Effects is named from strings.json, and in English that is the title it had before."""
    for path, english in sounds.TITLES.items():
        assert sounds.sound_title(path) == english
