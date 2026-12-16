"""Tests for Other Rooms: the other players of Music Assistant, seen and controlled from a device."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

from music_assistant_models.enums import PlaybackState

from music_assistant.providers.squeezelite import otherrooms

OWN = "radio"


def _player(
    player_id: str,
    name: str,
    state: PlaybackState = PlaybackState.IDLE,
    title: str = "",
    artist: str = "",
    **extra: Any,
) -> SimpleNamespace:
    media = SimpleNamespace(title=title, artist=artist) if title else None
    return SimpleNamespace(
        player_id=player_id,
        name=name,
        playback_state=state,
        current_media=media,
        synced_to=extra.get("synced_to"),
        hide_in_ui=extra.get("hide_in_ui", False),
        powered=extra.get("powered", True),
        can_group_with=extra.get("can_group_with", set()),
        volume_level=extra.get("volume_level", 30),
    )


def _mass(*players: SimpleNamespace, queue_items: int = 5) -> MagicMock:
    mass = MagicMock()
    by_id = {player.player_id: player for player in players}
    mass.players.all_players.return_value = list(players)
    mass.players.get_player.side_effect = by_id.get
    mass.players.cmd_group = AsyncMock()
    mass.players.cmd_ungroup = AsyncMock()
    mass.players.cmd_play_pause = AsyncMock()
    mass.players.cmd_volume_set = AsyncMock()
    mass.player_queues.get_active_queue.side_effect = lambda pid: SimpleNamespace(
        queue_id=f"q-{pid}", items=queue_items
    )
    mass.player_queues.transfer_queue = AsyncMock()
    return mass


def _texts(answer: dict[str, Any]) -> list[str]:
    return [row["text"] for row in answer["item_loop"]]


async def test_the_other_players_are_listed_with_what_they_play() -> None:
    """The device itself, hidden players and players synced to another are left out."""
    mass = _mass(
        _player(OWN, "Radio"),
        _player("kitchen", "Kitchen", PlaybackState.PLAYING, "Lucky Day", "Rex Orange County"),
        _player("bath", "Bath", PlaybackState.PAUSED),
        _player("office", "Office", powered=False),
        _player("bath2", "Bath speaker 2", synced_to="bath"),
        _player("hidden", "Hidden", hide_in_ui=True),
    )
    answer = await otherrooms.handle(mass, OWN, "items", {})
    assert _texts(answer) == [
        "Bath\nPaused",
        "Kitchen\nLucky Day – Rex Orange County",  # noqa: RUF001
        "Office\nOff",
    ]


async def test_with_no_other_player_a_row_says_so() -> None:
    """An empty list would look broken."""
    answer = await otherrooms.handle(_mass(_player(OWN, "Radio")), OWN, "items", {})
    assert _texts(answer) == ["No other players"]


async def test_a_player_offers_to_bring_and_send_music_listen_along_and_control_it() -> None:
    """Listening along is offered only to a player the device can group with."""
    kitchen = _player(
        "kitchen",
        "Kitchen",
        PlaybackState.PLAYING,
        "Lucky Day",
        can_group_with={OWN},
        volume_level=40,
    )
    mass = _mass(_player(OWN, "Radio"), kitchen)
    answer = await otherrooms.handle(mass, OWN, "player", {"id": "kitchen"})
    assert _texts(answer) == [
        "Kitchen\nLucky Day",
        "Bring the music here",
        "Send the music there",
        "Listen along",
        "Pause / Play",
        "Louder",
        "Quieter",
    ]
    louder = answer["item_loop"][-2]
    assert louder["choiceStrings"] == ["40"]
    assert louder["actions"]["do"]["choices"][0]["params"] == {"id": "kitchen", "up": 1}
    assert louder["actions"]["do"]["nextWindow"] == "refresh"
    fetch = answer["item_loop"][1]["actions"]["go"]
    assert fetch["cmd"] == ["marooms", "fetch"]
    assert fetch["params"] == {"id": "kitchen"}
    assert fetch["nextWindow"] == "nowPlaying"


async def test_a_player_the_device_already_listens_to_offers_to_stop() -> None:
    """The device in the player's group gets Stop listening along instead of Listen along."""
    kitchen = _player("kitchen", "Kitchen", PlaybackState.PLAYING, "Song", can_group_with={OWN})
    mass = _mass(_player(OWN, "Radio", synced_to="kitchen"), kitchen)
    texts = _texts(await otherrooms.handle(mass, OWN, "player", {"id": "kitchen"}))
    assert "Stop listening along" in texts
    assert "Listen along" not in texts


async def test_an_empty_queue_cannot_be_brought_here() -> None:
    """Nothing to move."""
    mass = _mass(_player(OWN, "Radio"), _player("kitchen", "Kitchen"), queue_items=0)
    texts = _texts(await otherrooms.handle(mass, OWN, "player", {"id": "kitchen"}))
    assert "Bring the music here" not in texts
    assert "Send the music there" not in texts


async def test_bringing_the_music_here_moves_the_queue_and_plays_it() -> None:
    """The queue of the other player moves to the device's player."""
    mass = _mass(
        _player(OWN, "Radio"), _player("kitchen", "Kitchen", PlaybackState.PLAYING, "Song")
    )
    assert await otherrooms.handle(mass, OWN, "fetch", {"id": "kitchen"}) == {}
    mass.player_queues.transfer_queue.assert_awaited_once_with("q-kitchen", OWN, auto_play=True)


async def test_sending_the_music_there_moves_the_own_queue_and_plays_it() -> None:
    """The device's queue moves to the other player."""
    mass = _mass(_player(OWN, "Radio"), _player("kitchen", "Kitchen"))
    assert await otherrooms.handle(mass, OWN, "send", {"id": "kitchen"}) == {}
    mass.player_queues.transfer_queue.assert_awaited_once_with(
        f"q-{OWN}", "kitchen", auto_play=True
    )


async def test_listening_along_and_stopping_group_and_ungroup_the_device() -> None:
    """The device joins the other player's group, and leaves it again."""
    mass = _mass(_player(OWN, "Radio"), _player("kitchen", "Kitchen"))
    await otherrooms.handle(mass, OWN, "join", {"id": "kitchen"})
    mass.players.cmd_group.assert_awaited_once_with(OWN, "kitchen")
    await otherrooms.handle(mass, OWN, "leave", {"id": "kitchen"})
    mass.players.cmd_ungroup.assert_awaited_once_with(OWN)


async def test_the_volume_moves_in_steps_and_stays_within_bounds() -> None:
    """Louder and quieter change the other player's volume by a step, never past 0 or 100."""
    mass = _mass(_player(OWN, "Radio"), _player("loud", "Loud", volume_level=98))
    await otherrooms.handle(mass, OWN, "volume", {"id": "loud", "up": 1})
    mass.players.cmd_volume_set.assert_awaited_with("loud", 100)
    mass = _mass(_player(OWN, "Radio"), _player("quiet", "Quiet", volume_level=3))
    await otherrooms.handle(mass, OWN, "volume", {"id": "quiet", "up": 0})
    mass.players.cmd_volume_set.assert_awaited_with("quiet", 0)


async def test_a_command_that_fails_shows_why() -> None:
    """A player that refuses gives a row with the reason instead of an error."""
    mass = _mass(_player(OWN, "Radio"), _player("kitchen", "Kitchen"))
    mass.players.cmd_group.side_effect = RuntimeError("cannot group")
    answer = await otherrooms.handle(mass, OWN, "join", {"id": "kitchen"})
    assert _texts(answer) == ["That did not work: cannot group"]


async def test_an_unknown_player_is_not_available() -> None:
    """A player gone since the list was shown."""
    answer = await otherrooms.handle(_mass(_player(OWN, "Radio")), OWN, "player", {"id": "gone"})
    assert _texts(answer) == ["Not available"]


def test_other_rooms_is_an_app_with_an_icon() -> None:
    """The device lists the entry under My Apps, with the speaker icon."""
    item = otherrooms.menu_item()
    assert item["isApp"] == 1
    assert item["window"]["icon"] == "haextras/icons/speaker.png"
