"""Tests for the answer to the Home Assistant Clock screensaver."""

from __future__ import annotations

import datetime as dt
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from music_assistant.providers.squeezelite import alarmclock, applets, haextras, hascreensaver


def _state(entity: str, state: str, **attributes: Any) -> dict[str, Any]:
    return {"entity_id": entity, "state": state, "attributes": attributes}


@pytest.fixture
def with_ha(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Install a Home Assistant plugin with labeled entities and their states."""

    def install(
        labeled: list[str] | None, states: list[dict[str, Any]] | None = None
    ) -> MagicMock | None:
        ha = None
        if labeled is not None:
            ha = MagicMock()
            known = states or []

            async def get_states(
                *, entity_ids: list[str] | None = None, domains: list[str] | None = None
            ) -> list[dict[str, Any]]:
                return [
                    state
                    for state in known
                    if state["entity_id"] in (entity_ids or [])
                    or state["entity_id"].split(".")[0] in (domains or [])
                ]

            ha.get_states = AsyncMock(side_effect=get_states)
        monkeypatch.setattr(haextras, "home_assistant", lambda _mass: ha)

        async def labeled_entities(_ha: Any) -> list[str] | None:
            return labeled

        monkeypatch.setattr(haextras, "labeled_entities", labeled_entities)
        return ha

    return install


@pytest.fixture
def no_alarm(monkeypatch: pytest.MonkeyPatch) -> None:
    """Give every player an empty alarm book."""
    monkeypatch.setattr(alarmclock.AlarmBook, "load", classmethod(lambda cls, _m, _p: cls()))


@pytest.mark.usefixtures("no_alarm")
async def test_without_home_assistant_the_clock_is_shown_alone(with_ha: Any) -> None:
    """No weather, no sensors, no banner, and the poll interval the applet needs."""
    with_ha(None)
    answer = await hascreensaver.reply(MagicMock(), "00:04:20:aa:bb:cc")
    assert answer["poll_interval"] == hascreensaver.POLL_SECONDS
    assert answer["sensors_loop"] == []
    assert answer["weather_icon"] == ""
    assert answer["alert_active"] == 0
    assert answer["alarm_active"] == 0


@pytest.mark.usefixtures("no_alarm")
async def test_the_labeled_entities_fill_the_screensaver(with_ha: Any) -> None:
    """The weather symbol, the sensors by name with their units, and the banner of an open door."""
    with_ha(
        [
            "binary_sensor.front_door",
            "binary_sensor.motion",
            "light.hall",
            "sensor.outside",
            "sensor.humidity",
            "sensor.washer",
            "weather.home",
        ],
        [
            _state("weather.home", "partlycloudy"),
            _state("sensor.outside", "-2.5", friendly_name="Outside", unit_of_measurement="°C"),
            _state("sensor.humidity", "unavailable", friendly_name="Humidity"),
            _state("sensor.washer", "spin_cycle", friendly_name="Washer"),
            _state(
                "binary_sensor.front_door", "on", friendly_name="Front door", device_class="door"
            ),
            _state("binary_sensor.motion", "on", friendly_name="Motion", device_class="motion"),
        ],
    )
    answer = await hascreensaver.reply(MagicMock(), "00:04:20:aa:bb:cc")
    assert answer["weather_icon"] == "partlycloudy"
    assert answer["alert_active"] == 1
    assert answer["alert_text"] == "Front door is open"
    assert answer["sensors_loop"] == [
        {"slot": 1, "label": "Humidity", "value": "--", "unit": "", "ok": 0},
        {"slot": 2, "label": "Outside", "value": "-2.5", "unit": "°C", "ok": 1},
        {"slot": 3, "label": "Washer", "value": "Spin cycle", "unit": "", "ok": 1},
    ]


@pytest.mark.usefixtures("no_alarm")
async def test_at_most_four_sensors_are_shown(with_ha: Any) -> None:
    """The applet has room for four."""
    names = [f"sensor.s{index}" for index in range(6)]
    with_ha(names, [_state(name, "1", friendly_name=name) for name in names])
    answer = await hascreensaver.reply(MagicMock(), "player")
    assert [row["label"] for row in answer["sensors_loop"]] == names[:4]


@pytest.mark.usefixtures("no_alarm")
async def test_a_closed_door_shows_no_banner(with_ha: Any) -> None:
    """Only an open door, window or garage door opens the banner."""
    with_ha(
        ["binary_sensor.window"],
        [_state("binary_sensor.window", "off", friendly_name="Window", device_class="window")],
    )
    answer = await hascreensaver.reply(MagicMock(), "player")
    assert answer["alert_active"] == 0
    assert answer["alert_text"] == ""


@pytest.mark.usefixtures("no_alarm")
async def test_home_assistant_failing_still_shows_the_clock(with_ha: Any) -> None:
    """An error from Home Assistant leaves the clock and the alarm badge."""
    ha = with_ha(["sensor.outside"])
    ha.get_states.side_effect = RuntimeError("gone")
    answer = await hascreensaver.reply(MagicMock(), "player")
    assert answer["sensors_loop"] == []
    assert answer["mode"] == "unconfigured"


async def test_the_next_alarm_shows_on_the_badge(
    with_ha: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The badge shows the time of the player's next alarm."""
    with_ha(None)
    book = MagicMock()
    book.next_alarm.return_value = (MagicMock(), dt.datetime(2026, 12, 17, 6, 45, tzinfo=dt.UTC))
    monkeypatch.setattr(alarmclock.AlarmBook, "load", lambda _m, _p: book)
    answer = await hascreensaver.reply(MagicMock(), "player")
    assert answer["alarm_active"] == 1
    assert answer["alarm_time"] == "06:45"


def test_the_applet_is_offered_with_its_license() -> None:
    """The zip is there, with the MIT license of its authors."""
    import zipfile  # noqa: PLC0415 - only this test opens the zip

    path = applets.APPLET_DIR / "HAScreenSaver.zip"
    with zipfile.ZipFile(path) as archive:
        names = set(archive.namelist())
        assert "MIT License" in archive.read("LICENSE.txt").decode()
    assert {"HAScreenSaverApplet.lua", "HAScreenSaverMeta.lua", "strings.txt"} <= names
    assert applets.APPLETS["HAScreenSaver.zip"]["name"] == "HAScreenSaver"


@pytest.mark.usefixtures("no_alarm")
async def test_without_a_labeled_weather_entity_the_first_in_home_assistant_is_used(
    with_ha: Any,
) -> None:
    """The weather symbol shows even before anything carries the label."""
    with_ha(
        [],
        [_state("weather.zuhause", "rainy"), _state("weather.forecast_home", "sunny")],
    )
    answer = await hascreensaver.reply(MagicMock(), "player")
    assert answer["weather_icon"] == "sunny"
