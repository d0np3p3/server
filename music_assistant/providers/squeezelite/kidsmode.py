"""
Kids mode: a device that shows only the favorites of the user it browses as, and no search, library, apps or settings.

The favorites are those of the Music Assistant user set in the player's "Browse as" setting, so a parent fills the kids'
menu by marking playlists, audiobooks and stations as favorites of that user. A device is put into kids mode from its Settings
menu, and taken out of it from the Parents row of the kids' menu, which asks for the PIN of the player's settings. The device's
own menus (its Settings for the screen, audio and network) are the device's and stay.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from music_assistant_models.config_entries import ConfigEntry
from music_assistant_models.enums import ConfigEntryType

from . import devicetexts

if TYPE_CHECKING:
    from music_assistant.mass import MusicAssistant

COMMAND = "makids"
CONF_KIDS_MODE = "kids_mode"
CONF_KIDS_PIN = "kids_mode_pin"
PIN_LENGTH = 4
ICON_PARENTS = "html/images/ma_kidsparents.png"
ICON_KIDS_MODE = "html/images/ma_kidsmode.png"
CONFIG_ENTRIES = (
    ConfigEntry(
        key=CONF_KIDS_MODE,
        type=ConfigEntryType.BOOLEAN,
        default_value=False,
        required=False,
    ),
    ConfigEntry(
        key=CONF_KIDS_PIN,
        type=ConfigEntryType.STRING,
        default_value="",
        required=False,
    ),
)


def enabled(mass: MusicAssistant, player_id: str) -> bool:
    """
    Return whether a device is in kids mode.

    :param mass: The Music Assistant instance.
    :param player_id: The id of the device.
    """
    return mass.config.get_protocol_value(player_id, CONF_KIDS_MODE, False) is True


def home_items(favorites_icon: str) -> list[dict[str, Any]]:
    """
    Return the entries of the kids' home menu: the favorites, and the Parents row that asks for the PIN.

    :param favorites_icon: The icon of the favorites entry.
    """
    return [
        {
            "node": "home",
            "id": "maKidsFavorites",
            "text": devicetexts.text("device.favorites"),
            "homeMenuText": devicetexts.text("device.favorites"),
            "icon": favorites_icon,
            "weight": 10,
            "actions": {
                "go": {
                    "cmd": ["browselibrary", "items"],
                    "params": {"menu": 1, "mode": "favorites"},
                }
            },
        },
        {
            "node": "home",
            "id": "maKidsParents",
            "text": devicetexts.text("device.kids_parents"),
            "icon": ICON_PARENTS,
            "weight": 1000,
            "input": {"len": PIN_LENGTH, "allowedChars": "0123456789", "_kbType": "numeric"},
            "actions": {
                "go": {
                    "player": 0,
                    "cmd": [COMMAND, "unlock"],
                    "params": {"pin": "__TAGGEDINPUT__"},
                }
            },
        },
    ]


def settings_item() -> dict[str, Any]:
    """Return the entry of the device's Settings menu that puts it into kids mode."""
    return {
        "node": "settings",
        "id": "maKidsModeOn",
        "text": devicetexts.text("device.kids_mode"),
        "icon": ICON_KIDS_MODE,
        "weight": 66,
        "actions": {"go": {"player": 0, "cmd": [COMMAND, "lock"]}},
    }


def switch(
    mass: MusicAssistant, player_id: str, subcommand: str, kwargs: dict[str, Any]
) -> str | None:
    """
    Put a device into kids mode or take it out, and return the message to show; None when it was switched.

    Kids mode is only switched on with a PIN set, so the device cannot be locked without a way back on the device itself.

    :param mass: The Music Assistant instance.
    :param player_id: The id of the device.
    :param subcommand: "lock" or "unlock".
    :param kwargs: The parameters of the command; "pin" holds what was typed for "unlock".
    """
    pin = str(mass.config.get_protocol_value(player_id, CONF_KIDS_PIN, "") or "").strip()
    if subcommand == "lock":
        if not pin:
            return devicetexts.text("device.kids_no_pin")
        mass.config.set_protocol_value(player_id, CONF_KIDS_MODE, True)
        return None
    if subcommand == "unlock":
        if pin and not _same_pin(kwargs.get("pin", ""), pin):
            return devicetexts.text("device.kids_wrong_pin")
        mass.config.set_protocol_value(player_id, CONF_KIDS_MODE, False)
        return None
    return devicetexts.text("device.not_available")


def _same_pin(typed: Any, pin: str) -> bool:
    """Return whether what was typed is the PIN; the CLI hands digits over as a number, without leading zeros."""
    if isinstance(typed, int) and pin.isdecimal():
        return typed == int(pin)
    return str(typed).strip() == pin
