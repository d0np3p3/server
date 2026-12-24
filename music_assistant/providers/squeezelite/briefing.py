"""
The morning briefing: after an alarm is turned off, the player says the time, the weather and the day's appointments.

The weather and the calendars are the Home Assistant entities that carry the HA Extras label (the first weather entity, and
every calendar), read through Music Assistant's Home Assistant plugin; Music Assistant speaks the text with its own text to
speech as an announcement. A Squeezebox gives it when its alarm is turned off on the device and its player setting asks for
it. A TECHO5 device (an Echo running TECHO5) gives it when Home Assistant reports that its alarm was stopped, on the Music
Assistant player of the same name, if the provider setting asks for it.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import logging
from typing import TYPE_CHECKING, Any

from music_assistant_models.config_entries import ConfigEntry
from music_assistant_models.enums import ConfigEntryType

from . import devicetexts, haextras

if TYPE_CHECKING:
    from collections.abc import Callable

    from music_assistant.mass import MusicAssistant

LOGGER = logging.getLogger(__name__)

CONF_BRIEFING = "morning_briefing"
CONFIG_ENTRY = ConfigEntry(
    key=CONF_BRIEFING,
    type=ConfigEntryType.BOOLEAN,
    default_value=False,
    required=False,
)

CONF_TECHO5_BRIEFING = "techo5_morning_briefing"
TECHO5_CONFIG_ENTRY = ConfigEntry(
    key=CONF_TECHO5_BRIEFING,
    type=ConfigEntryType.BOOLEAN,
    default_value=False,
    required=False,
)
TECHO5_EVENT = "esphome.techo5_alarm"
# how often the watcher checks that it listens to the Home Assistant plugin there is now
CHECK_SECONDS = 60

# the weather conditions Home Assistant names; any other is left out of the text
CONDITIONS = frozenset(
    {
        "clear-night",
        "cloudy",
        "exceptional",
        "fog",
        "hail",
        "lightning",
        "lightning-rainy",
        "partlycloudy",
        "pouring",
        "rainy",
        "snowy",
        "snowy-rainy",
        "sunny",
        "windy",
        "windy-variant",
    }
)
MAX_APPOINTMENTS = 5


def enabled(mass: MusicAssistant, protocol_id: str) -> bool:
    """
    Return whether a Squeezebox gives the briefing after its alarm.

    :param mass: The Music Assistant instance.
    :param protocol_id: The id of the device's squeezelite protocol.
    """
    return bool(mass.config.get_protocol_value(protocol_id, CONF_BRIEFING, False))


async def give(mass: MusicAssistant, player_id: str, language: str) -> None:
    """
    Speak the briefing on a player; a failure is logged, never raised.

    :param mass: The Music Assistant instance.
    :param player_id: The Music Assistant player to speak on.
    :param language: The language to speak in, as a device sends it ("de"), "" for English.
    """
    try:
        async with devicetexts.speaking(mass, language):
            text = await compose(mass, dt.datetime.now().astimezone())
        await mass.players.play_announcement(
            player_id,
            message=text,
            language=language.split("-", maxsplit=1)[0].split("_", maxsplit=1)[0] or None,
        )
    except Exception:  # the alarm is over either way; the briefing only adds to it
        LOGGER.warning("The morning briefing on %s failed", player_id, exc_info=True)


async def compose(mass: MusicAssistant, now: dt.datetime) -> str:
    """
    Return the text of the briefing, in the language of the request being answered.

    :param mass: The Music Assistant instance.
    :param now: The time it is given at, with its time zone.
    """
    parts = [devicetexts.text("device.briefing_hello", f"{now:%H:%M}")]
    ha = haextras.home_assistant(mass)
    if ha is None:
        return " ".join(parts)
    # what Home Assistant cannot tell just now is left out, the rest is still said
    try:
        entities = await haextras.labeled_entities(ha) or []
    except Exception:
        LOGGER.warning("The briefing has no answer from Home Assistant", exc_info=True)
        return " ".join(parts)
    weather = next((entity for entity in entities if entity.startswith("weather.")), None)
    calendars = [entity for entity in entities if entity.startswith("calendar.")]
    sections = [_weather(ha, weather)] if weather is not None else []
    sections.append(_appointments(ha, calendars, now))
    for section in sections:
        try:
            parts += await section
        except Exception:
            LOGGER.warning("A part of the briefing is left out", exc_info=True)
    return " ".join(part for part in parts if part)


class Techo5Watcher:
    """Give the briefing on the Music Assistant player of a TECHO5 device whose alarm was stopped."""

    def __init__(self, mass: MusicAssistant, wanted: Callable[[], bool]) -> None:
        """
        Initialize.

        :param mass: The Music Assistant instance.
        :param wanted: Returns whether the provider setting asks for the briefing on TECHO5 devices.
        """
        self._mass = mass
        self._wanted = wanted
        self._unsubscribe: Callable[[], None] | None = None
        self._ha: Any = None
        self._tasks: set[asyncio.Task[None]] = set()

    async def run(self) -> None:
        """Listen for the alarm events of TECHO5 devices, also through a Home Assistant plugin set up or reloaded later."""
        try:
            while True:
                ha = haextras.home_assistant(self._mass)
                if ha is not self._ha:
                    self._unlisten()
                    if ha is not None:
                        try:
                            self._unsubscribe = await ha.hass.subscribe_events(
                                self.on_event, TECHO5_EVENT
                            )
                        except Exception:  # not connected yet: tried again
                            LOGGER.debug("Not listening to TECHO5 alarms yet", exc_info=True)
                            ha = None
                    self._ha = ha
                await asyncio.sleep(CHECK_SECONDS)
        finally:
            self._unlisten()

    def _unlisten(self) -> None:
        if self._unsubscribe is not None:
            with contextlib.suppress(Exception):
                self._unsubscribe()
            self._unsubscribe = None
        self._ha = None

    def on_event(self, event: Any) -> None:
        """
        Handle an alarm event of a TECHO5 device.

        :param event: The Home Assistant event; its data names the step ("stopped") and the device.
        """
        data = event.get("data", {}) if isinstance(event, dict) else {}
        if data.get("event") != "stopped" or not self._wanted():
            return
        player_id = player_named(self._mass, str(data.get("device", "")))
        if player_id is None:
            LOGGER.info(
                "No Music Assistant player is named %s for its briefing", data.get("device")
            )
            return
        task = asyncio.create_task(give(self._mass, player_id, self._mass.metadata.locale))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)


def player_named(mass: MusicAssistant, name: str) -> str | None:
    """
    Return the id of the Music Assistant player with a name, ignoring case.

    :param mass: The Music Assistant instance.
    :param name: The name, as the TECHO5 device calls itself.
    """
    wanted = name.strip().casefold()
    if not wanted:
        return None
    for player in mass.players.iter_players(return_unavailable=False):
        if player.name.strip().casefold() == wanted:
            return str(player.player_id)
    return None


async def _weather(ha: Any, entity_id: str) -> list[str]:
    """Return the sentences on the weather: now, and the highest and lowest of the day."""
    states = await ha.get_states(entity_ids=[entity_id])
    if not states:
        return []
    state = states[0]
    parts = []
    condition = str(state.get("state", ""))
    temperature = state.get("attributes", {}).get("temperature")
    if temperature is not None:
        parts.append(devicetexts.text("device.briefing_temperature", _degrees(temperature)))
    if condition in CONDITIONS:
        parts.append(devicetexts.text(f"device.weather_{condition.replace('-', '_')}"))
    forecast = await _service(ha, "weather", "get_forecasts", entity_id, {"type": "daily"})
    days = forecast.get("forecast", []) if isinstance(forecast, dict) else []
    if days and days[0].get("temperature") is not None:
        today = days[0]
        if today.get("templow") is not None:
            parts.append(
                devicetexts.text(
                    "device.briefing_range",
                    _degrees(today["templow"]),
                    _degrees(today["temperature"]),
                )
            )
        else:
            parts.append(devicetexts.text("device.briefing_high", _degrees(today["temperature"])))
    return parts


async def _appointments(ha: Any, calendars: list[str], now: dt.datetime) -> list[str]:
    """Return the sentence on the day's appointments, the first few, from now to midnight."""
    end = dt.datetime.combine(now.date() + dt.timedelta(days=1), dt.time(), tzinfo=now.tzinfo)
    found: list[tuple[str, str]] = []
    for calendar in calendars:
        answer = await _service(
            ha,
            "calendar",
            "get_events",
            calendar,
            {"start_date_time": now.isoformat(), "end_date_time": end.isoformat()},
        )
        events = answer.get("events", []) if isinstance(answer, dict) else []
        for event in events:
            start = str(event.get("start", ""))
            found.append((start, _appointment(start, str(event.get("summary", "")))))
    if not calendars:
        return []
    if not found:
        return [devicetexts.text("device.briefing_no_appointments")]
    found.sort()
    listed = ", ".join(text for _start, text in found[:MAX_APPOINTMENTS])
    return [devicetexts.text("device.briefing_appointments", listed)]


def _appointment(start: str, summary: str) -> str:
    """Return one appointment as spoken: its time (none for a whole day) and its title."""
    if "T" not in start:
        return summary
    try:
        at = dt.datetime.fromisoformat(start)
    except ValueError:
        return summary
    return f"{at:%H:%M} {summary}"


async def _service(ha: Any, domain: str, service: str, entity_id: str, data: dict[str, Any]) -> Any:
    """Call a Home Assistant action that answers, and return its answer for the entity."""
    result = await ha.hass.send_command(
        "call_service",
        domain=domain,
        service=service,
        service_data=data,
        target={"entity_id": entity_id},
        return_response=True,
    )
    response = result.get("response", {}) if isinstance(result, dict) else {}
    return response.get(entity_id, {}) if isinstance(response, dict) else {}


def _degrees(value: Any) -> str:
    try:
        return str(round(float(value)))
    except TypeError, ValueError:
        return str(value)
