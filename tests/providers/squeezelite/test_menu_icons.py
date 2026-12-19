"""Every menu entry this provider adds has an icon, and the icon file exists."""

from typing import Any

import pytest

from music_assistant.providers.squeezelite import kidsmode, servicebrowse, sleeptimer
from music_assistant.providers.squeezelite.browselibrary import _resolve_static_icon_path


def _entries() -> list[dict[str, Any]]:
    return [
        servicebrowse.menu_item(),
        servicebrowse.recommended_item(),
        *kidsmode.home_items("html/images/favorites_40x40_m.png"),
        kidsmode.settings_item(),
        sleeptimer.menu_item(),
    ]


@pytest.mark.parametrize("entry", _entries(), ids=lambda entry: entry["id"])
def test_entry_has_an_icon_file(entry: dict[str, Any]) -> None:
    """The icon is a file in static/, also when the device asks for a sized one."""
    icon = entry["icon"]
    assert icon.startswith("html/images/")
    name = icon.removeprefix("html/images/").removesuffix(".png")
    assert _resolve_static_icon_path(f"{name}.png") is not None
    assert _resolve_static_icon_path(f"{name}_40x40_m.png") is not None
