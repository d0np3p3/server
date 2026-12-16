"""
The Home Assistant Clock screensaver: a clock with the weather, a few sensors, an open-door banner and the next alarm.

The screensaver is the HAScreenSaver applet of Nornode's lms-ha-screensaver (MIT license), which this provider offers in the
Applet Installer. On Lyrion the applet's server plugin answers its request "hascreensaver sensors" with a Home Assistant
address and token of its own; here the answer comes from Music Assistant's Home Assistant plugin, from the entities that carry
the HA Extras label: the first weather entity (with none labeled, the first in Home Assistant) gives the weather symbol, the
first sensors are shown with their values, and an open door, window or garage door shows the banner. The alarm badge shows
the player's next alarm of its own alarm clock.
"""

from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING, Any

from . import alarmclock, devicetexts, haextras

if TYPE_CHECKING:
    from music_assistant.mass import MusicAssistant

LOGGER = logging.getLogger(__name__)

COMMAND = "hascreensaver"
# the applet asks this often, in seconds
POLL_SECONDS = 60
MAX_SENSORS = 4
SENSOR_DOMAINS = ("sensor",)
# the binary sensors whose "on" opens the banner
OPENING_CLASSES = frozenset({"door", "window", "garage_door", "opening"})
UNREADABLE = frozenset({"", "unknown", "unavailable"})

# Home Assistant's weather condition -> the applet's weather symbol
WEATHER_ICONS = {
    "sunny": "sunny",
    "clear-night": "clear_night",
    "partlycloudy": "partlycloudy",
    "cloudy": "cloudy",
    "rainy": "rainy",
    "pouring": "pouring",
    "hail": "hail",
    "snowy": "snowy",
    "snowy-rainy": "snowy_rainy",
    "fog": "fog",
    "lightning": "lightning",
    "lightning-rainy": "lightning_rainy",
    "windy": "windy",
    "windy-variant": "windy_variant",
    "exceptional": "exceptional",
}

_NUMBER = re.compile(r"^[+-]?(?:\d+\.?\d*|\.\d+)$")


async def reply(mass: MusicAssistant, player_id: str) -> dict[str, Any]:
    """
    Return the answer to the applet's request "hascreensaver sensors".

    Without Home Assistant the clock and the alarm badge are still there, with no weather and no sensors.

    :param mass: The Music Assistant instance.
    :param player_id: The device the screensaver runs on.
    """
    answer: dict[str, Any] = {
        "poll_interval": POLL_SECONDS,
        "font_name": "FreeSansBold",
        "background_style": "slate",
        "weather_size": "large",
        "label_size": "default",
        "label_bold": 0,
        "value_size": "default",
        "clock_size": "default",
        "clock_color": "",
        "value_color": "",
        "label_color": "",
        "unit_color": "",
        **_alarm(mass, player_id),
        "weather_icon": "",
        "alert_active": 0,
        "alert_text": "",
        "sensors_loop": [],
        "mode": "unconfigured",
        "config_scope": "default",
    }
    ha = haextras.home_assistant(mass)
    if ha is None:
        return answer
    try:
        answer.update(await _from_home_assistant(ha))
    except Exception as err:  # noqa: BLE001 - Home Assistant away or answering oddly: show the clock alone
        LOGGER.debug("The screensaver could not read Home Assistant: %s", err)
    return answer


def _alarm(mass: MusicAssistant, player_id: str) -> dict[str, Any]:
    found = alarmclock.AlarmBook.load(mass, player_id).next_alarm(alarmclock.now_local())
    if found is None:
        return {"alarm_active": 0, "alarm_time": ""}
    return {"alarm_active": 1, "alarm_time": found[1].strftime("%H:%M")}


async def _from_home_assistant(ha: Any) -> dict[str, Any]:
    labeled = await haextras.labeled_entities(ha) or []
    weather = next((entity for entity in labeled if entity.startswith("weather.")), None)
    if weather is None:
        # without a labeled weather entity, Home Assistant's own (the first there is) gives the symbol
        weathers = await ha.get_states(domains=["weather"])
        weather = min((str(state["entity_id"]) for state in weathers), default=None)
    sensors = [entity for entity in labeled if entity.split(".", 1)[0] in SENSOR_DOMAINS]
    openings = [entity for entity in labeled if entity.startswith("binary_sensor.")]
    wanted = [*([weather] if weather else []), *sensors, *openings]
    states = (
        {state["entity_id"]: state for state in await ha.get_states(entity_ids=wanted)}
        if wanted
        else {}
    )

    shown = sorted((states[entity] for entity in sensors if entity in states), key=_name_key)[
        :MAX_SENSORS
    ]
    alert = next(
        (
            devicetexts.text("device.screensaver_open", _name(state))
            for state in sorted((states[e] for e in openings if e in states), key=_name_key)
            if _attributes(state).get("device_class") in OPENING_CLASSES
            and state.get("state") == "on"
        ),
        "",
    )
    weather_state = states.get(weather) if weather else None
    return {
        "mode": "home_assistant",
        "weather_icon": WEATHER_ICONS.get(str((weather_state or {}).get("state", "")), ""),
        "alert_active": 1 if alert else 0,
        "alert_text": alert,
        "sensors_loop": [_sensor(state, slot) for slot, state in enumerate(shown, start=1)],
    }


def _sensor(state: dict[str, Any], slot: int) -> dict[str, Any]:
    raw = str(state.get("state", "")).strip()
    row: dict[str, Any] = {"slot": slot, "label": _name(state), "value": "--", "unit": "", "ok": 0}
    if raw.casefold() in UNREADABLE:
        return row
    row["ok"] = 1
    if _NUMBER.match(raw):
        row["value"] = raw
        row["unit"] = str(_attributes(state).get("unit_of_measurement") or "")
    else:
        row["value"] = raw.replace("_", " ").capitalize()
    return row


def _attributes(state: dict[str, Any]) -> dict[str, Any]:
    attributes = state.get("attributes")
    return attributes if isinstance(attributes, dict) else {}


def _name(state: dict[str, Any]) -> str:
    return str(_attributes(state).get("friendly_name") or state.get("entity_id", ""))


def _name_key(state: dict[str, Any]) -> str:
    return _name(state).casefold()
