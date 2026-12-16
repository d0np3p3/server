"""
Other Rooms: what the other players of Music Assistant play, from the menu of a device.

A device lists the other players with what each plays. For one of them it can bring that music over (its queue moves to
the device and plays on from where it was), listen along (the device joins the player's group), or control it (pause,
louder, quieter) with the device's own buttons and wheel.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from music_assistant_models.enums import PlaybackState

from . import devicetexts

if TYPE_CHECKING:
    from music_assistant.mass import MusicAssistant
    from music_assistant.models.player import Player

LOGGER = logging.getLogger(__name__)

COMMAND = "marooms"
VOLUME_STEP = 5


def menu_item() -> dict[str, Any]:
    """Return the Other Rooms entry, which the device lists under My Apps."""
    return {
        "node": "home",
        "isApp": 1,
        "id": "maOtherRooms",
        "text": devicetexts.text("device.other_rooms"),
        "homeMenuText": devicetexts.text("device.other_rooms"),
        "weight": 25,
        "actions": {"go": {"player": 0, "cmd": [COMMAND, "items"], "params": {"menu": 1}}},
        # the client reads the tile icon from here when there is a window block
        "window": {"windowStyle": "text_list", "icon": "haextras/icons/speaker.png"},
    }


async def handle(
    mass: MusicAssistant, own_player_id: str, subcommand: str, kwargs: dict[str, Any]
) -> dict[str, Any]:
    """
    Answer an Other Rooms command of a device.

    :param mass: The Music Assistant instance.
    :param own_player_id: The Music Assistant player the device belongs to.
    :param subcommand: What the device asks: items, player, fetch, send, join, leave, playpause or volume.
    :param kwargs: The parameters of the command; "id" names the other player.
    """
    if subcommand == "items":
        return _listing(rooms_rows(mass, own_player_id))
    other = mass.players.get_player(str(kwargs.get("id", "")))
    if other is None:
        return _listing([_row(devicetexts.text("device.not_available"))])
    if subcommand == "player":
        return _listing(player_rows(mass, own_player_id, other))
    try:
        message = await _run(mass, own_player_id, other, subcommand, kwargs)
    except Exception as err:  # noqa: BLE001 - a player that refuses must not break the menu
        LOGGER.warning("Other Rooms: %s on %s failed: %s", subcommand, other.name, err)
        return _listing([_row(devicetexts.text("device.room_failed", err))])
    return _listing([_row(message)]) if message else {}


def rooms_rows(mass: MusicAssistant, own_player_id: str) -> list[dict[str, Any]]:
    """
    Return a row for each other player the device may see, with what it plays.

    A player synced to another is left out; it is listed with the player it follows.

    :param mass: The Music Assistant instance.
    :param own_player_id: The Music Assistant player the device belongs to.
    """
    others = [
        player
        for player in mass.players.all_players(return_unavailable=False)
        if player.player_id != own_player_id and not player.synced_to and not player.hide_in_ui
    ]
    others.sort(key=lambda player: player.name.casefold())
    rows = [
        _row(
            f"{player.name}\n{_what_plays(player)}",
            {
                "player": 0,
                "cmd": [COMMAND, "player"],
                "params": {"menu": 1, "id": player.player_id},
            },
        )
        for player in others
    ]
    return rows or [_row(devicetexts.text("device.room_no_other"))]


def player_rows(mass: MusicAssistant, own_player_id: str, other: Player) -> list[dict[str, Any]]:
    """
    Return the choices for one other player: bring its music here, send ours there, listen along, and control it.

    :param mass: The Music Assistant instance.
    :param own_player_id: The Music Assistant player the device belongs to.
    :param other: The other player.
    """

    def action(subcommand: str, next_window: str, **params: Any) -> dict[str, Any]:
        return {
            "player": 0,
            "cmd": [COMMAND, subcommand],
            "params": {"id": other.player_id, **params},
            "nextWindow": next_window,
        }

    rows = [_row(f"{other.name}\n{_what_plays(other)}", action("player", "refresh", menu=1))]
    queue = mass.player_queues.get_active_queue(other.player_id)
    if queue is not None and queue.items:
        rows.append(_row(devicetexts.text("device.room_fetch"), action("fetch", "nowPlaying")))
    own_queue = mass.player_queues.get_active_queue(own_player_id)
    if own_queue is not None and own_queue.items:
        rows.append(_row(devicetexts.text("device.room_send"), action("send", "refresh")))
    own = mass.players.get_player(own_player_id)
    if own is not None and own.synced_to == other.player_id:
        rows.append(_row(devicetexts.text("device.room_leave"), action("leave", "parent")))
    elif own is not None and own_player_id in other.can_group_with:
        rows.append(_row(devicetexts.text("device.room_join"), action("join", "nowPlaying")))
    if other.playback_state in (PlaybackState.PLAYING, PlaybackState.PAUSED):
        rows.append(
            _row(devicetexts.text("device.room_play_pause"), action("playpause", "refresh"))
        )
    if other.volume_level is not None:
        rows.append(_volume_row("device.room_louder", other, 1))
        rows.append(_volume_row("device.room_quieter", other, 0))
    return rows


async def _run(
    mass: MusicAssistant, own_player_id: str, other: Player, subcommand: str, kwargs: dict[str, Any]
) -> str:
    """Carry out a choice and return the message to show, "" for none."""
    if subcommand == "fetch":
        queue = mass.player_queues.get_active_queue(other.player_id)
        if queue is None:
            return devicetexts.text("device.not_available")
        await mass.player_queues.transfer_queue(queue.queue_id, own_player_id, auto_play=True)
        return ""
    if subcommand == "send":
        own_queue = mass.player_queues.get_active_queue(own_player_id)
        if own_queue is None:
            return devicetexts.text("device.not_available")
        await mass.player_queues.transfer_queue(own_queue.queue_id, other.player_id, auto_play=True)
        return ""
    if subcommand == "join":
        await mass.players.cmd_group(own_player_id, other.player_id)
        return ""
    if subcommand == "leave":
        await mass.players.cmd_ungroup(own_player_id)
        return ""
    if subcommand == "playpause":
        await mass.players.cmd_play_pause(other.player_id)
        return ""
    if subcommand == "volume":
        current = other.volume_level or 0
        step = VOLUME_STEP if str(kwargs.get("up", "1")) == "1" else -VOLUME_STEP
        await mass.players.cmd_volume_set(other.player_id, max(0, min(100, current + step)))
        return ""
    return devicetexts.text("device.not_available")


def _what_plays(player: Player) -> str:
    """Return the second line of a player's row: its track, or that it is paused, idle or off."""
    media = player.current_media
    if player.playback_state == PlaybackState.PLAYING and media is not None and media.title:
        return (
            devicetexts.text("device.room_playing", media.title, media.artist)
            if media.artist
            else media.title
        )
    if player.playback_state == PlaybackState.PAUSED:
        return devicetexts.text("device.room_paused")
    if player.powered is False:
        return devicetexts.text("device.room_off")
    return devicetexts.text("device.room_idle")


def _volume_row(text_key: str, other: Player, up: int) -> dict[str, Any]:
    """
    Return a row that turns the other player louder or quieter, with its volume at the right.

    The volume is the one choice of a choice row, which the device shows at the right of the text; selecting the row
    "changes" the choice, which sends the command.

    :param text_key: The text of the row.
    :param other: The other player.
    :param up: 1 to turn it louder, 0 quieter.
    """
    command = {
        "player": 0,
        "cmd": [COMMAND, "volume"],
        "params": {"id": other.player_id, "up": up},
    }
    return {
        "text": devicetexts.text(text_key),
        "choiceStrings": [str(other.volume_level)],
        "selectedIndex": 1,
        "actions": {"do": {"choices": [command], "nextWindow": "refresh"}},
    }


def _row(text: str, action: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return a menu row; one without an action only closes the window."""
    action = action or {"player": 0, "cmd": ["jiveblankcommand"], "nextWindow": "parent"}
    return {"text": text, "type": "text", "style": "item", "actions": {"go": action}}


def _listing(rows: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "count": len(rows),
        "offset": 0,
        "window": {"windowStyle": "text_list"},
        "item_loop": rows,
    }
