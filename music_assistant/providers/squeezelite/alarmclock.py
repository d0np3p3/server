"""
The alarm clock of the Squeezebox devices that keep their own alarm timer (Radio, Touch, Controller, Boom).

These devices do not need the server when an alarm is due. They only need to be told the time of the next alarm, in the status
they poll (alarm_state "set", alarm_version 2 and the epoch time in alarm_next2); their AlarmSnooze applet keeps it, runs a timer
of its own, wakes the device and, when no stream is playing, sounds the built-in alarm tone, snoozing or stopping when a button
is pressed. So Music Assistant only stores the alarms and answers the menus of the device's Settings > Alarm Clock, built the way
a Logitech Media Server builds them but without a choice of sound, shuffle, fade or volume, which belong to a server that plays
the alarm. A device without the applet (a piCorePlayer) never rings, so it does not get the menus.

Each alarm has a sound, as on Lyrion: the player's first preset (the default), one of the sounds of Sounds & Effects (see
sounds), what an "alarm" command named in its url (Home Assistant's Squeezebox integration), or the device's own alarm tone.

The alarms of a player are stored with its settings as one JSON text.
"""

from __future__ import annotations

import datetime as dt
import functools
import json
import secrets
import time as _time
import zoneinfo
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, Any

from music_assistant.helpers.datetime import host_timezone_name

from . import devicetexts, sounds

if TYPE_CHECKING:
    from aioslimproto.client import SlimClient

    from music_assistant import MusicAssistant

    from .alarmring import Ring

CONF_ALARMS = "alarms"
# the volume a device rings its own alarm sound at, and the one the server plays its alarm sound at
ALARM_VOLUME = 43
# after the alarm sound is stopped the player is looked at this many times, this many seconds apart, in case it started again
ALARM_STOP_CHECKS = 3
ALARM_STOP_CHECK_SECONDS = 1.5
# the player setting that holds what the server plays when an alarm goes off (the first preset)
ALARM_PRESET_KEY = "preset_1"
# the Model of the devices that have the AlarmSnooze applet (Squeezebox Radio, Touch, Controller and Boom)
ALARM_MODELS = frozenset({"baby", "fab4", "controller", "boom"})
# the sound of an alarm: "" is the first preset, BUILTIN_SOUND the device's own tone, "loop://<path>" a sound of Sounds &
# Effects, anything else a uri that Music Assistant plays
BUILTIN_SOUND = "builtin"
# the keys of the titles of the sounds that are not one of Sounds & Effects
_SOUND_TITLE_KEYS = {"": "device.first_preset", BUILTIN_SOUND: "device.builtin_alarm_tone"}
# the keys of the names of the days, Sunday first
DAY_NAME_KEYS = tuple(
    f"device.{day}"
    for day in ("sunday", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday")
)
ALL_DAYS = "1111111"
DEFAULT_NEW_ALARM_TIME = 7 * 3600  # the time the entry window starts on
# a one-time alarm stays switched on this long after it is due, so the alarm ringer is sure to see it
FIRED_GRACE_SECONDS = 10
SNOOZE_SECONDS = 540
TIMEOUT_SECONDS = 3600


@dataclass
class Alarm:
    """One alarm: a time of day (seconds since midnight), the days it rings on (Sunday first) and whether it repeats."""

    id: str
    time: int
    days: str = ALL_DAYS
    enabled: bool = True
    repeat: bool = True
    # for a one-time alarm: when it is next due (epoch seconds), so it can be switched off once that has passed
    due: int = 0


def supports_alarms(model: str | None) -> bool:
    """Return whether a device of this model keeps its own alarm timer (and so can be given alarms)."""
    return model in ALARM_MODELS


def _same_id(alarm_id: str, wanted: Any) -> bool:
    """
    Return whether an alarm id is the one a command named.

    The parser of the commands turns a tag value that looks like a number into one, so the id 1e5 comes back as 100000.0.
    """
    if alarm_id == str(wanted):
        return True
    try:
        return float(alarm_id) == float(wanted)
    except TypeError, ValueError:
        return False


def format_time(seconds: int) -> str:
    """Return a time of day as the device shows it, for example "12:32 PM"."""
    hour, minute = divmod(seconds // 60, 60)
    return f"{(hour % 12) or 12}:{minute:02d} {'AM' if hour < 12 else 'PM'}"


@functools.cache
def _zone() -> zoneinfo.ZoneInfo:
    # looking up the host's zone searches the time zone files, too slow for every status and every second
    return zoneinfo.ZoneInfo(host_timezone_name())


def next_occurrence(alarm: Alarm, now: dt.datetime) -> dt.datetime | None:
    """
    Return the first time after now that the alarm is due, or None when it has no day.

    A time that a change to daylight saving time skips is due as much later as the clock was put forward, and
    one that the change back repeats is due the first time.

    :param alarm: The alarm.
    :param now: The current time, with its time zone.
    """
    hours, rest = divmod(alarm.time, 3600)
    minutes, seconds = divmod(rest, 60)
    for offset in range(8):
        day = now.date() + dt.timedelta(days=offset)
        if alarm.days[(day.weekday() + 1) % 7] != "1":
            continue
        due = dt.datetime.combine(day, dt.time(hours % 24, minutes, seconds), tzinfo=now.tzinfo)
        # datetimes of one time zone are compared by their clock time, which jumps with the time change
        if due.timestamp() > now.timestamp():
            return dt.datetime.fromtimestamp(due.timestamp(), tz=now.tzinfo)
    return None


def _stored_alarm(item: Any) -> Alarm | None:
    """Return the alarm of a stored entry, without what this version does not know, or None if it is unreadable."""
    try:
        return Alarm(
            id=str(item["id"]),
            time=int(item["time"]),
            days=str(item.get("days", ALL_DAYS)).ljust(7, "0")[:7],
            enabled=bool(item.get("enabled", True)),
            repeat=bool(item.get("repeat", True)),
            due=int(item.get("due", 0)),
        )
    except KeyError, TypeError, ValueError, AttributeError, OverflowError:
        return None


class AlarmBook:
    """The alarms of one player and whether alarms are on at all (the "All Alarms" switch)."""

    def __init__(self, enabled: bool = True, alarms: list[Alarm] | None = None) -> None:
        """Initialize the alarms of a player."""
        self.enabled = enabled
        self.alarms = alarms or []
        # the sound of each alarm that does not play the first preset, by the alarm's id; kept apart from the alarms,
        # so that alarms stored before there were sounds, or read by a version without them, stay readable
        self.sounds: dict[str, str] = {}

    @classmethod
    def load(cls, mass: MusicAssistant, player_id: str) -> AlarmBook:
        """Read the alarms stored with a player's settings; nothing stored, or something unreadable, is no alarms."""
        raw = mass.config.get_protocol_value(player_id, CONF_ALARMS, "")
        try:
            data = json.loads(str(raw)) if raw else {}
            alarms = [
                alarm
                for item in data.get("alarms", [])
                if (alarm := _stored_alarm(item)) is not None
            ]
            book = cls(bool(data.get("enabled", True)), alarms)
            stored = data.get("sounds")
            for alarm_id, sound in (stored if isinstance(stored, dict) else {}).items():
                book.set_sound(str(alarm_id), sound)
            return book
        except ValueError, TypeError, AttributeError:
            return cls()

    def save(self, mass: MusicAssistant, player_id: str) -> None:
        """Store the alarms with the player's settings."""
        data = {
            "enabled": self.enabled,
            "alarms": [asdict(alarm) for alarm in self.alarms],
            "sounds": {key: value for key, value in self.sounds.items() if self.get(key)},
        }
        mass.config.set_protocol_value(player_id, CONF_ALARMS, json.dumps(data))

    def sound_of(self, alarm_id: str) -> str:
        """Return the sound of an alarm: "" for the first preset (see BUILTIN_SOUND for the others)."""
        return self.sounds.get(alarm_id, "")

    def set_sound(self, alarm_id: str, sound: Any) -> None:
        """Set the sound of an alarm; nothing, "0" or CURRENT_PLAYLIST is the first preset, as on Lyrion."""
        if (value := str(sound or "").strip()) not in ("", "0", "CURRENT_PLAYLIST"):
            self.sounds[alarm_id] = value
        else:
            self.sounds.pop(alarm_id, None)

    def get(self, alarm_id: Any) -> Alarm | None:
        """Return the alarm with this id."""
        return next((alarm for alarm in self.alarms if _same_id(alarm.id, alarm_id)), None)

    def switch_off_fired(self, now: dt.datetime) -> bool:
        """Switch off the one-time alarms whose time has passed; returns whether any was."""
        changed = False
        for alarm in self.alarms:
            if (
                alarm.enabled
                and not alarm.repeat
                and alarm.due
                and now.timestamp() > alarm.due + FIRED_GRACE_SECONDS
            ):
                alarm.enabled = False
                alarm.due = 0
                changed = True
        return changed

    def arm(self, alarm: Alarm, now: dt.datetime) -> None:
        """Note when a one-time alarm is next due, which is how it is known to have rung later."""
        due = next_occurrence(alarm, now) if alarm.enabled and not alarm.repeat else None
        alarm.due = int(due.timestamp()) if due else 0

    def next_alarm(
        self, now: dt.datetime, *, just_due: bool = True
    ) -> tuple[Alarm, dt.datetime] | None:
        """
        Return the alarm that is due first, with the time, or None when nothing is due.

        :param now: The current time.
        :param just_due: Whether an alarm that fell due in the last few seconds still counts as the next one. A
            device's own timer fires about a second after the server's clock reaches the time, and a device that is
            told in that second that the next alarm is another one (or none) cancels the one that is about to ring.
        """
        if not self.enabled:
            return None
        found: tuple[Alarm, dt.datetime] | None = None
        grace = FIRED_GRACE_SECONDS if just_due else 0
        since = dt.datetime.fromtimestamp(now.timestamp() - grace, tz=now.tzinfo)
        for alarm in self.alarms:
            if not alarm.enabled:
                continue
            due = next_occurrence(alarm, since)
            if due is not None and (found is None or due.timestamp() < found[1].timestamp()):
                found = (alarm, due)
        return found


def status_fields(
    mass: MusicAssistant,
    player_id: str,
    now: dt.datetime | None = None,
    ring: Ring | None = None,
) -> dict[str, Any]:
    """
    Return the alarm fields of the player's status: the time of the next alarm, or that there is none.

    One-time alarms that have rung are switched off here, which is also where the next alarm moves on after one has rung.

    :param mass: The Music Assistant instance.
    :param player_id: The player the status is for.
    :param now: The current time (for tests).
    :param ring: The alarm that is going off on the player now, if one is.
    """
    now = now or now_local()
    book = AlarmBook.load(mass, player_id)
    if book.switch_off_fired(now):
        book.save(mass, player_id)
    found = book.next_alarm(now, just_due=ring is None)
    if ring is not None:
        # while an alarm is going off or snoozed, the time that matters is when a snoozed one rings again
        wake = ring.until if ring.state == "snooze" else (found[1].timestamp() if found else 0)
        return {
            "alarm_state": ring.state,
            "alarm_version": 2,
            "alarm_next": int(wake),
            "alarm_snooze_seconds": SNOOZE_SECONDS,
            "alarm_timeout_seconds": TIMEOUT_SECONDS,
        }
    if found is None:
        return {"alarm_state": "none", "alarm_version": 2, "alarm_next": 0}
    alarm, due = found
    epoch = int(due.timestamp())
    return {
        "alarm_state": "set",
        "alarm_version": 2,
        "alarm_next": epoch,
        "alarm_next2": epoch,
        "alarm_repeat": int(alarm.repeat),
        "alarm_days": alarm.days,
        "alarm_snooze_seconds": SNOOZE_SECONDS,
        "alarm_timeout_seconds": TIMEOUT_SECONDS,
    }


def hand_to_player(client: SlimClient, fields: dict[str, Any]) -> bool:
    """
    Give the player the next alarm of status_fields, so that aioslimproto reports it in every status it sends.

    aioslimproto keeps the alarm through a reconnect of the player, so a Wi-Fi drop does not disarm it.

    :param client: The player's connection.
    :param fields: The alarm fields from status_fields.
    :returns: False for an alarm that is going off or snoozed: aioslimproto has no such state, so those fields go into
        the status as they are.
    """
    state = fields.get("alarm_state")
    if state == "set":
        if client.alarm != fields:
            try:
                client.set_alarm(
                    next_at=int(fields["alarm_next2"]),
                    repeat=bool(fields["alarm_repeat"]),
                    days=str(fields["alarm_days"]),
                    snooze_seconds=int(fields["alarm_snooze_seconds"]),
                    timeout_seconds=int(fields["alarm_timeout_seconds"]),
                )
            except ValueError:
                # aioslimproto takes no alarm whose time has passed (the minute it rings):
                # the fields then go into the status as they are
                return False
        return True
    if state == "none":
        if client.alarm is not None:
            client.clear_alarm()
        return True
    return False


def _days_list(days: str) -> str:
    return ",".join(str(index) for index, flag in enumerate(days) if flag == "1")


def _days_from_list(value: str) -> str:
    chosen = {part for part in value.split(",") if part.strip().isdigit()}
    return "".join("1" if str(index) in chosen else "0" for index in range(7))


def _update_params(alarm: Alarm) -> dict[str, str]:
    return {
        "time": str(alarm.time),
        "id": alarm.id,
        "enabled": str(int(alarm.enabled)),
        "days": _days_list(alarm.days),
    }


def _time_entry(
    title: str, initial: int, action: dict[str, Any], next_window: str
) -> dict[str, Any]:
    return {
        "text": title,
        "nextWindow": next_window,
        "input": {
            "help": {"text": devicetexts.text("device.alarm_time_help")},
            "initialText": initial,
            "_inputStyle": "time",
            "len": 1,
            "title": title,
        },
        "actions": {"do": action},
    }


def settings_menu(book: AlarmBook) -> dict[str, Any]:
    """Return Settings > Alarm Clock: the All Alarms switch, one row for each alarm, and Add Alarm."""
    items: list[dict[str, Any]] = [
        {
            "text": devicetexts.text("device.all_alarms"),
            "choiceStrings": [devicetexts.text("device.off"), devicetexts.text("device.on")],
            "selectedIndex": 2 if book.enabled else 1,
            "actions": {
                "do": {
                    "choices": [
                        {"player": 0, "cmd": ["alarm", "disableall"]},
                        {"player": 0, "cmd": ["alarm", "enableall"]},
                    ]
                }
            },
        }
    ]
    for number, alarm in enumerate(book.alarms, 1):
        items.append(
            {
                "text": devicetexts.text("device.alarm_row", number, format_time(alarm.time)),
                "actions": {
                    "go": {"player": 0, "cmd": ["jiveupdatealarm"], "params": _update_params(alarm)}
                },
            }
        )
    items.append(
        _time_entry(
            devicetexts.text("device.add_alarm"),
            DEFAULT_NEW_ALARM_TIME,
            {
                "player": 0,
                "cmd": ["alarm", "add"],
                "params": {"enabled": 1, "time": "__TAGGEDINPUT__"},
            },
            "refresh",
        )
    )
    return {"count": len(items), "offset": "0", "item_loop": items}


def sound_title(sound: str) -> str:
    """
    Return how an alarm's sound is shown.

    :param sound: The sound as an alarm stores it.
    """
    if sound in _SOUND_TITLE_KEYS:
        return devicetexts.text(_SOUND_TITLE_KEYS[sound])
    path = sounds.sound_path(sound)
    return sounds.sound_title(path) if path else sound


def sound_menu(alarm: Alarm, sound: str, category: Any = None) -> dict[str, Any]:
    """
    Return the choice of an alarm's sound: the first preset, the device's own tone and the categories of Sounds & Effects.

    :param alarm: The alarm.
    :param sound: Its sound now.
    :param category: The category of Sounds & Effects to list the sounds of, or None for the first screen.
    """

    def choice(title: str, value: str) -> dict[str, Any]:
        actions: dict[str, Any] = {
            "do": {
                "player": 0,
                "cmd": ["alarm", "update"],
                "params": {"id": alarm.id, "url": value or "0"},
            }
        }
        if path := sounds.sound_path(value):
            # the device plays this when Play is pressed on the row, so a sound can be heard before it is chosen
            actions["preview"] = {
                "player": 0,
                "cmd": ["masounds", "play"],
                "params": {"path": path, "once": 1},
            }
        return {
            "text": title,
            "radio": int(value == sound),
            "onClick": "refreshOrigin",
            "actions": actions,
        }

    if category:
        items = [
            choice(title, f"{sounds.LOOP_PREFIX}{path}")
            for path, title in sounds.sounds_of(str(category))
        ]
    else:
        items = [choice(devicetexts.text(key), value) for value, key in _SOUND_TITLE_KEYS.items()]
        items += [
            {
                "text": sounds.category_title(key),
                "actions": {
                    "go": {
                        "player": 0,
                        "cmd": ["jiveupdatealarm"],
                        "params": {"id": alarm.id, "sound": 1, "category": key},
                    }
                },
            }
            for key in sorted(
                sounds.CATEGORIES, key=lambda key: sounds.category_title(key).casefold()
            )
        ]
    return {"count": len(items), "offset": "0", "item_loop": items}


def update_menu(alarm: Alarm, sound: str = "") -> dict[str, Any]:
    """
    Return the screen of one alarm: on or off, the time, the days, the sound, repeat or one time, and remove.

    :param alarm: The alarm.
    :param sound: Its sound, as the alarm stores it.
    """

    def update(**params: Any) -> dict[str, Any]:
        return {"player": 0, "cmd": ["alarm", "update"], "params": {"id": alarm.id, **params}}

    items: list[dict[str, Any]] = [
        {
            "text": devicetexts.text("device.enabled"),
            "checkbox": int(alarm.enabled),
            "onClick": "refreshOrigin",
            "actions": {"on": update(enabled=1), "off": update(enabled=0)},
        },
        _time_entry(
            devicetexts.text("device.set_time"),
            alarm.time,
            {**update(time="__TAGGEDINPUT__")},
            "parent",
        ),
        {
            "text": devicetexts.text("device.choose_days"),
            "actions": {
                "go": {"player": 0, "cmd": ["jiveupdatealarmdays"], "params": {"id": alarm.id}}
            },
        },
        {
            "text": devicetexts.text("device.alarm_sound", sound_title(sound)),
            "actions": {
                "go": {
                    "player": 0,
                    "cmd": ["jiveupdatealarm"],
                    "params": {"id": alarm.id, "sound": 1},
                }
            },
        },
        {
            "text": devicetexts.text("device.repeat_alarm"),
            "radio": int(alarm.repeat),
            "onClick": "refreshOrigin",
            "actions": {"do": update(repeat=1)},
        },
        {
            "text": devicetexts.text("device.one_time_alarm"),
            "radio": int(not alarm.repeat),
            "onClick": "refreshOrigin",
            "actions": {"do": update(repeat=0)},
        },
        {
            "text": devicetexts.text("device.remove_alarm"),
            "count": 2,
            "offset": 0,
            "item_loop": [
                {
                    "text": devicetexts.text("device.cancel"),
                    "nextWindow": "parent",
                    "actions": {"go": {"player": 0, "cmd": ["jiveblankcommand"]}},
                },
                {
                    "text": devicetexts.text("device.remove_alarm"),
                    "nextWindow": "grandparent",
                    "actions": {
                        "go": {"player": 0, "cmd": ["alarm", "delete"], "params": {"id": alarm.id}}
                    },
                },
            ],
        },
    ]
    return {"count": len(items), "offset": "0", "item_loop": items}


def days_menu(alarm: Alarm) -> dict[str, Any]:
    """Return the days of an alarm as seven checkboxes, Sunday first."""
    items = [
        {
            "text": devicetexts.text(name_key),
            "checkbox": int(alarm.days[index] == "1"),
            "onClick": "refreshGrandparent",
            "actions": {
                "on": {
                    "player": 0,
                    "cmd": ["alarm", "update"],
                    "params": {"id": alarm.id, "dowAdd": str(index)},
                },
                "off": {
                    "player": 0,
                    "cmd": ["alarm", "update"],
                    "params": {"id": alarm.id, "dowDel": str(index)},
                },
            },
        }
        for index, name_key in enumerate(DAY_NAME_KEYS)
    ]
    return {"count": 7, "offset": "0", "item_loop": items}


def alarms_query(book: AlarmBook, alarm_filter: str = "all") -> dict[str, Any]:
    """Return the answer to the "alarms" query: the stored alarms (filter "enabled" leaves out the ones that are off)."""
    chosen = [alarm for alarm in book.alarms if alarm.enabled or alarm_filter != "enabled"]
    return {
        "count": len(chosen),
        "fade": "0",
        "alarms_loop": [
            {
                "id": alarm.id,
                "time": str(alarm.time),
                "dow": _days_list(alarm.days),
                "enabled": str(int(alarm.enabled)),
                "repeat": str(int(alarm.repeat)),
                # Home Assistant's Squeezebox integration reads both for every alarm: the volume the
                # sound is played at and the sound ("" is the first preset)
                "volume": str(ALARM_VOLUME),
                "url": book.sound_of(alarm.id),
            }
            for alarm in chosen
        ],
    }


def _as_int(value: Any, default: int = 0) -> int:
    try:
        return int(str(value))
    except ValueError:
        return default


def alarm_command(
    book: AlarmBook, args: list[Any], kwargs: dict[str, Any], now: dt.datetime
) -> dict[str, Any]:
    """
    Apply an "alarm" command (add, update, delete, enableall, disableall) to the alarms; returns its answer.

    :param book: The alarms of the player; the caller stores them afterwards.
    :param args: The positional arguments: the first is what to do.
    :param kwargs: The tagged arguments, such as id, time, enabled, repeat, dowAdd and dowDel.
    :param now: The current time.
    """
    what = str(args[0]) if args else ""
    if what == "enableall":
        book.enabled = True
    elif what == "disableall":
        book.enabled = False
    elif what == "add":
        alarm = Alarm(
            # starts with a letter, so that the parser of the commands cannot take it for a number (1e5)
            id=f"a{secrets.token_hex(3)}",
            time=_as_int(kwargs.get("time"), DEFAULT_NEW_ALARM_TIME) % 86400,
            days=_days_from_list(str(kwargs["dow"])) if "dow" in kwargs else ALL_DAYS,
            enabled=bool(_as_int(kwargs.get("enabled"), 1)),
            repeat=bool(_as_int(kwargs.get("repeat"), 1)),
        )
        book.arm(alarm, now)
        book.alarms.append(alarm)
        if "url" in kwargs:
            book.set_sound(alarm.id, kwargs["url"])
        return {"id": alarm.id}
    elif what == "delete":
        book.alarms = [alarm for alarm in book.alarms if not _same_id(alarm.id, kwargs.get("id"))]
    elif what == "update" and (target := book.get(kwargs.get("id"))) is not None:
        if "time" in kwargs:
            target.time = _as_int(kwargs["time"], target.time) % 86400
        if "enabled" in kwargs:
            target.enabled = bool(_as_int(kwargs["enabled"], 1))
        if "repeat" in kwargs:
            target.repeat = bool(_as_int(kwargs["repeat"], 1))
        if "dow" in kwargs:
            target.days = _days_from_list(str(kwargs["dow"]))
        if "url" in kwargs:
            book.set_sound(target.id, kwargs["url"])
        flags = list(target.days)
        if "dowAdd" in kwargs and 0 <= _as_int(kwargs["dowAdd"], -1) < 7:
            flags[_as_int(kwargs["dowAdd"])] = "1"
        if "dowDel" in kwargs and 0 <= _as_int(kwargs["dowDel"], -1) < 7:
            flags[_as_int(kwargs["dowDel"])] = "0"
        target.days = "".join(flags)
        book.arm(target, now)
    return {}


def now_local() -> dt.datetime:
    """Return the current time in the host's time zone."""
    return local_time(_time.time())


def local_time(epoch: float) -> dt.datetime:
    """Return an epoch time as a time in the host's time zone."""
    return dt.datetime.fromtimestamp(epoch, _zone())
