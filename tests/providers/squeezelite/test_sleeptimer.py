"""Tests for the sleep timer of a Squeezebox and the messages Home Assistant shows on it."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, MagicMock, patch

from aioslimproto.cli import SlimCLICommand, parse_args
from music_assistant_models.errors import PlayerUnavailableError

from music_assistant.providers.squeezelite import browselibrary as bl
from music_assistant.providers.squeezelite import sleeptimer
from music_assistant.providers.squeezelite.sleeptimer import SleepTimers

if TYPE_CHECKING:
    import pytest

PLAYER = "aa:bb:cc:dd:ee:ff"


def _timers(volume: int | None = 40) -> tuple[SleepTimers, AsyncMock, AsyncMock, AsyncMock]:
    set_volume, turn_off, changed = AsyncMock(), AsyncMock(), AsyncMock()
    return (
        SleepTimers(lambda _id: volume, set_volume, turn_off, changed),
        set_volume,
        turn_off,
        changed,
    )


async def test_the_timer_fades_out_switches_off_and_puts_the_volume_back() -> None:
    """When the timer runs out the volume goes down step by step, then the device goes off."""
    timers, set_volume, turn_off, changed = _timers()
    with (
        patch.object(sleeptimer, "FADE_SECONDS", 0.05),
        patch.object(sleeptimer, "FADE_STEPS", 5),
    ):
        await timers.set(PLAYER, 1)
        assert timers.status_fields(PLAYER)["sleep"] == 1
        await asyncio.sleep(1.3)
    volumes = [call.args[1] for call in set_volume.await_args_list]
    assert volumes == [32, 24, 16, 8, 0, 40]
    turn_off.assert_awaited_once_with(PLAYER)
    assert timers.remaining(PLAYER) == 0
    assert timers.status_fields(PLAYER) == {}
    assert changed.await_count == 2


async def test_a_cancelled_timer_switches_nothing_off() -> None:
    """Sleep 0 cancels the timer."""
    timers, _set_volume, turn_off, _changed = _timers()
    await timers.set(PLAYER, 60)
    assert 55 <= timers.remaining(PLAYER) <= 60
    await timers.set(PLAYER, 0)
    await asyncio.sleep(0)
    assert timers.remaining(PLAYER) == 0
    turn_off.assert_not_awaited()


async def test_the_sleep_menu_offers_the_times_and_cancel_while_a_timer_runs() -> None:
    """Without a timer the menu lists the times; with one it says how long and can cancel it."""
    idle = sleeptimer.menu(0)
    texts = [row["text"] for row in idle["item_loop"]]
    assert texts[0] == "Sleep in 15 minutes"
    assert "Fall asleep to Rain (30 min)" in texts
    running = sleeptimer.menu(600)
    assert running["item_loop"][0]["text"] == "Sleeping in 10 minutes"
    assert running["item_loop"][1]["actions"]["go"]["params"] == {"seconds": 0}


def _handler() -> Any:
    handler: Any = bl.BrowseLibraryHandler.__new__(bl.BrowseLibraryHandler)
    cli = MagicMock()
    client = SimpleNamespace(play_url=AsyncMock(), current_media=None)
    handler.provider = SimpleNamespace(
        slimproto=SimpleNamespace(cli=cli, get_player=lambda _id: client, ip_address="10.0.0.2")
    )
    cli.cli_port_json = 9000
    handler.mass = MagicMock()
    handler.mass.players.get_player_id_of_protocol.return_value = None
    handler.mass.players.cmd_stop = AsyncMock()
    handler.mass.player_queues.get_active_queue.return_value = None
    handler._sleep_timers = SimpleNamespace(set=AsyncMock(), remaining=lambda _id: 120)
    return handler


def _cmd(command: str, *args: Any, **kwargs: Any) -> SimpleNamespace:
    return SimpleNamespace(
        command=command, player_id=PLAYER, args=list(args), kwargs=kwargs, raw_args=list(args)
    )


async def test_sleep_sets_the_timer_and_answers_the_time_left() -> None:
    """The device's sleep command sets the timer; sleep ? asks how long is left."""
    handler = _handler()
    assert await handler._handle_sleep(_cmd("sleep", 900)) == {}
    handler._sleep_timers.set.assert_awaited_once_with(PLAYER, 900)
    assert await handler._handle_sleep(_cmd("sleep", "?")) == {"_sleep": 120}


async def test_falling_asleep_to_a_sound_plays_it_and_sets_the_timer() -> None:
    """The Sleep menu's "Fall asleep to" rows play the sound in a loop until the timer runs out."""
    handler = _handler()
    await handler._handle_sleep(_cmd("sleep", seconds=1800, sound="natural/rain_outside.mp3"))
    client = handler.provider.slimproto.get_player(PLAYER)
    assert client.play_url.await_args.args[0].endswith("/natural/rain_outside.mp3")
    handler._sleep_timers.set.assert_awaited_once_with(PLAYER, 1800)


async def test_home_assistant_shows_a_message_on_the_display() -> None:
    """Lyrion's display and show commands show their lines for the given seconds."""
    handler = _handler()
    await handler._handle_display(_cmd("display", "Washing machine", "is done", 10))
    cli = handler.provider.slimproto.cli
    cli.push_show_briefly.assert_called_once_with(
        PLAYER, text=["Washing machine", "is done"], duration_ms=10000
    )
    cli.push_show_briefly.reset_mock()
    # a line with a colon is a line, and not a tagged parameter
    raw = ["Doorbell: front", "0815", 5]
    args, kwargs = parse_args(raw)
    await handler._handle_display(SlimCLICommand(PLAYER, "display", args, kwargs, raw_args=raw))
    cli.push_show_briefly.assert_called_once_with(
        PLAYER, text=["Doorbell: front", "0815"], duration_ms=5000
    )
    cli.push_show_briefly.reset_mock()
    await handler._handle_display(_cmd("show", line1="Doorbell", duration=5))
    cli.push_show_briefly.assert_called_once_with(PLAYER, text=["Doorbell"], duration_ms=5000)


async def test_a_failed_switch_off_is_not_logged_as_done(caplog: pytest.LogCaptureFixture) -> None:
    """The log tells what happened."""
    timers, _, turn_off, _ = _timers(volume=None)
    turn_off.side_effect = PlayerUnavailableError("gone")
    caplog.set_level("INFO")
    await timers._run(PLAYER, sleeptimer._Timer(1, 0.0))
    assert "could not switch it off" in caplog.text
    assert "ran out" not in caplog.text
