"""Tests for the morning briefing after an alarm, on a Squeezebox and on a TECHO5 device."""

from __future__ import annotations

import asyncio
import datetime as dt
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, create_autospec

import pytest
from hass_client import HomeAssistantClient

from music_assistant.providers.squeezelite import alarmring, briefing, haextras

NOW = dt.datetime(2026, 12, 16, 7, 5, tzinfo=dt.UTC)


def _ha(
    labeled: list[str],
    weather_state: dict[str, Any] | None = None,
    responses: dict[tuple[str, str], Any] | None = None,
) -> MagicMock:
    """Return a Home Assistant plugin with labeled entities, a weather state and the answers of its actions."""
    ha = MagicMock()
    ha.get_states = AsyncMock(return_value=[weather_state] if weather_state else [])
    answers = responses or {}

    async def send_command(_command: str, **kwargs: Any) -> dict[str, Any]:
        entity = kwargs["target"]["entity_id"]
        return {"response": {entity: answers.get((kwargs["service"], entity), {})}}

    ha.hass.send_command = AsyncMock(side_effect=send_command)
    ha.labeled = labeled
    return ha


@pytest.fixture
def with_ha(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Install a Home Assistant plugin for haextras to hand out."""

    def install(ha: MagicMock | None) -> None:
        monkeypatch.setattr(haextras, "home_assistant", lambda _mass: ha)

        async def labeled(_ha: Any) -> list[str]:
            return ha.labeled if ha is not None else []

        monkeypatch.setattr(haextras, "labeled_entities", labeled)

    return install


async def test_without_home_assistant_the_briefing_is_the_time(with_ha: Any) -> None:
    """No weather, no appointments, but still a greeting."""
    with_ha(None)
    assert await briefing.compose(MagicMock(), NOW) == "Good morning. It is 07:05."


async def test_the_briefing_has_the_weather_and_the_appointments_of_the_day(with_ha: Any) -> None:
    """The first labeled weather entity and every labeled calendar, appointments in time order."""
    ha = _ha(
        ["light.desk", "weather.home", "calendar.family", "calendar.work"],
        {"entity_id": "weather.home", "state": "rainy", "attributes": {"temperature": 3.4}},
        {
            ("get_forecasts", "weather.home"): {
                "forecast": [{"temperature": 8.2, "templow": 1.6, "condition": "rainy"}]
            },
            ("get_events", "calendar.family"): {
                "events": [{"start": "2026-12-16T14:30:00+00:00", "summary": "Parents' evening"}]
            },
            ("get_events", "calendar.work"): {
                "events": [
                    {"start": "2026-12-16T09:00:00+00:00", "summary": "Dentist"},
                    {"start": "2026-12-16", "summary": "Birthday Anna"},
                ]
            },
        },
    )
    with_ha(ha)
    text = await briefing.compose(MagicMock(), NOW)
    assert text == (
        "Good morning. It is 07:05. Outside it is 3 degrees. It is raining. "
        "Today between 2 and 8 degrees. "
        "Today: Birthday Anna, 09:00 Dentist, 14:30 Parents' evening."
    )
    events_call = next(
        call
        for call in ha.hass.send_command.await_args_list
        if call.kwargs["service"] == "get_events"
    )
    assert events_call.kwargs["service_data"] == {
        "start_date_time": "2026-12-16T07:05:00+00:00",
        "end_date_time": "2026-12-17T00:00:00+00:00",
    }
    assert events_call.kwargs["return_response"] is True


async def test_a_calendar_without_appointments_says_so(with_ha: Any) -> None:
    """A labeled calendar with an empty day."""
    with_ha(_ha(["calendar.family"]))
    text = await briefing.compose(MagicMock(), NOW)
    assert text == "Good morning. It is 07:05. No appointments today."


async def test_the_briefing_is_spoken_as_an_announcement_in_the_device_language(
    with_ha: Any,
) -> None:
    """Music Assistant's text to speech speaks it on the player."""
    with_ha(None)
    mass = MagicMock()
    mass.players.play_announcement = AsyncMock()
    await briefing.give(mass, "radio", "")
    mass.players.play_announcement.assert_awaited_once()
    call = mass.players.play_announcement.await_args
    assert call.args == ("radio",)
    assert call.kwargs["message"].startswith("Good morning. It is ")
    assert call.kwargs["language"] is None


async def test_a_failing_announcement_is_only_logged(with_ha: Any) -> None:
    """The alarm is over either way."""
    with_ha(None)
    mass = MagicMock()
    mass.players.play_announcement = AsyncMock(side_effect=RuntimeError("no tts"))
    await briefing.give(mass, "radio", "")


def _mass_with_players(*names: str) -> MagicMock:
    mass = MagicMock()
    players = [SimpleNamespace(player_id=f"id-{name}", name=name) for name in names]
    mass.players.iter_players.return_value = players
    mass.metadata.locale = "de_DE"
    return mass


def test_a_techo5_device_is_found_by_the_name_of_its_player() -> None:
    """Ignoring case and surrounding blanks."""
    mass = _mass_with_players("Kitchen Echo", "Bedroom Echo")
    assert briefing.player_named(mass, " bedroom echo ") == "id-Bedroom Echo"
    assert briefing.player_named(mass, "Office") is None
    assert briefing.player_named(mass, "") is None


async def test_a_stopped_techo5_alarm_gives_the_briefing_on_its_player(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only the stopped step, only when the setting asks for it, in the server's language."""
    given: list[tuple[str, str]] = []

    async def give(_mass: Any, player_id: str, language: str) -> None:
        given.append((player_id, language))

    monkeypatch.setattr(briefing, "give", give)
    mass = _mass_with_players("Bedroom Echo")
    wanted = True
    watcher = briefing.Techo5Watcher(mass, lambda: wanted)

    watcher.on_event({"data": {"event": "ringing", "device": "Bedroom Echo"}})
    watcher.on_event({"data": {"event": "snoozed", "device": "Bedroom Echo"}})
    watcher.on_event({"data": {"event": "stopped", "device": "Unknown"}})
    watcher.on_event({"data": {"event": "stopped", "device": "Bedroom Echo"}})
    wanted = False
    watcher.on_event({"data": {"event": "stopped", "device": "Bedroom Echo"}})
    await asyncio.sleep(0)

    assert given == [("id-Bedroom Echo", "de_DE")]


async def test_the_watcher_listens_to_the_alarm_events_of_home_assistant(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """It subscribes to the TECHO5 alarm event and lets go when stopped."""
    ha = MagicMock()
    unsubscribe = MagicMock()
    ha.hass = create_autospec(HomeAssistantClient, instance=True)
    ha.hass.subscribe_events.return_value = unsubscribe
    monkeypatch.setattr(haextras, "home_assistant", lambda _mass: ha)
    watcher = briefing.Techo5Watcher(MagicMock(), lambda: True)
    task = asyncio.create_task(watcher.run())
    await asyncio.sleep(0)
    ha.hass.subscribe_events.assert_awaited_once_with(watcher.on_event, "esphome.techo5_alarm")
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    unsubscribe.assert_called_once()


def _ringer(turned_off: AsyncMock) -> alarmring.AlarmRinger:
    return alarmring.AlarmRinger(
        MagicMock(), lambda: ["radio"], AsyncMock(), None, AsyncMock(), AsyncMock(), turned_off
    )


async def test_turning_a_going_off_alarm_off_on_the_device_is_reported() -> None:
    """The briefing follows a stop, not a snooze, and not a stop with no alarm going off."""
    turned_off = AsyncMock()
    ringer = _ringer(turned_off)
    await ringer.on_device_message("radio", {"stop": 1})
    turned_off.assert_not_awaited()

    ringer._rings["radio"] = alarmring.Ring(alarmring.STATE_ACTIVE, "a1", 0.0)
    await ringer.on_device_message("radio", {"snooze": 1})
    turned_off.assert_not_awaited()
    await ringer.on_device_message("radio", {"stop": 1})
    turned_off.assert_awaited_once_with("radio")


async def test_the_watcher_tries_again_when_home_assistant_is_not_connected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A subscription that fails at start is made at the next check."""
    ha = MagicMock()
    ha.hass.subscribe_events = AsyncMock(side_effect=[ConnectionError, MagicMock()])
    monkeypatch.setattr(haextras, "home_assistant", lambda _mass: ha)
    monkeypatch.setattr(briefing, "CHECK_SECONDS", 0)
    watcher = briefing.Techo5Watcher(MagicMock(), lambda: True)
    task = asyncio.create_task(watcher.run())
    for _ in range(6):
        await asyncio.sleep(0)
    assert ha.hass.subscribe_events.await_count == 2
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


async def test_a_part_home_assistant_cannot_answer_is_left_out(with_ha: Any) -> None:
    """The time and the appointments are still said when the weather fails."""
    ha = _ha(["weather.home", "calendar.family"])
    ha.get_states = AsyncMock(side_effect=TimeoutError)
    with_ha(ha)
    text = await briefing.compose(MagicMock(), NOW)
    assert text.startswith("Good morning. It is 07:05. ")
    assert "appointments" in text
