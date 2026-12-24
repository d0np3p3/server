"""
The sleep timer of a Squeezebox: the device's Sleep menu and the sleep button, as on Lyrion.

The device sends `sleep <seconds>` (0 cancels) and asks `sleep ?` for the time left. The server
keeps the timer: when it runs out the volume fades out over the last seconds, the player stops and
switches off, and its volume is put back for the next time it plays.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from music_assistant_models.errors import MusicAssistantError

from . import devicetexts

LOGGER = logging.getLogger(__name__)

# the volume fades out over the last seconds of the timer, in steps
FADE_SECONDS = 30
FADE_STEPS = 15


@dataclass
class _Timer:
    """A running sleep timer of one device."""

    seconds: int
    ends_at: float
    task: asyncio.Task[None] | None = field(default=None, repr=False)


class SleepTimers:
    """The sleep timers of the devices."""

    def __init__(
        self,
        volume_of: Callable[[str], int | None],
        set_volume: Callable[[str, int], Awaitable[None]],
        turn_off: Callable[[str], Awaitable[None]],
        changed: Callable[[str], Awaitable[None]],
    ) -> None:
        """
        Initialize the sleep timers.

        :param volume_of: Returns the volume of a device, None when it is not known.
        :param set_volume: Sets the volume of a device.
        :param turn_off: Stops what a device plays and switches it off.
        :param changed: Called when the timer of a device was set, ran out or was cancelled.
        """
        self._volume_of = volume_of
        self._set_volume = set_volume
        self._turn_off = turn_off
        self._changed = changed
        self._timers: dict[str, _Timer] = {}

    async def set(self, player_id: str, seconds: int) -> None:
        """
        Set the sleep timer of a device, or cancel it with 0.

        :param player_id: The device.
        :param seconds: How long until the device switches off.
        """
        self.cancel(player_id)
        if seconds > 0:
            timer = _Timer(seconds=seconds, ends_at=time.monotonic() + seconds)
            timer.task = asyncio.create_task(self._run(player_id, timer))
            self._timers[player_id] = timer
            LOGGER.info("Sleep timer of %s: off in %s minutes", player_id, round(seconds / 60))
        await self._changed(player_id)

    def cancel(self, player_id: str) -> None:
        """
        Cancel the sleep timer of a device, if it has one.

        :param player_id: The device.
        """
        if (timer := self._timers.pop(player_id, None)) and timer.task:
            timer.task.cancel()

    def remaining(self, player_id: str) -> int:
        """
        Return the seconds left on the sleep timer of a device, 0 when it has none.

        :param player_id: The device.
        """
        if (timer := self._timers.get(player_id)) is None:
            return 0
        return max(0, round(timer.ends_at - time.monotonic()))

    def status_fields(self, player_id: str) -> dict[str, int]:
        """
        Return the fields of the sleep timer in a device's status, as Lyrion reports them.

        :param player_id: The device.
        """
        if (timer := self._timers.get(player_id)) is None:
            return {}
        return {"sleep": timer.seconds, "will_sleep_in": self.remaining(player_id)}

    async def stop(self) -> None:
        """Cancel all sleep timers."""
        for player_id in list(self._timers):
            self.cancel(player_id)

    async def _run(self, player_id: str, timer: _Timer) -> None:
        """Wait for the timer, fade the volume out, then switch the device off."""
        await asyncio.sleep(max(0.0, timer.ends_at - time.monotonic() - FADE_SECONDS))
        volume = self._volume_of(player_id)
        try:
            if volume:
                fade = min(FADE_SECONDS, max(0.0, timer.ends_at - time.monotonic()))
                for step in range(1, FADE_STEPS + 1):
                    await asyncio.sleep(fade / FADE_STEPS)
                    await self._set_volume(player_id, round(volume * (1 - step / FADE_STEPS)))
            await self._turn_off(player_id)
            LOGGER.info("Sleep timer of %s ran out: switched off", player_id)
        except MusicAssistantError as err:
            # a player that went away while the timer ran: nothing to switch off
            LOGGER.warning("Sleep timer of %s could not switch it off: %s", player_id, err)
        finally:
            if volume:
                # the volume comes back for the next time the device plays
                with contextlib.suppress(Exception):
                    await self._set_volume(player_id, volume)
            if self._timers.get(player_id) is timer:
                del self._timers[player_id]
                with contextlib.suppress(Exception):
                    await self._changed(player_id)


def menu_item() -> dict[str, Any]:
    """Return the Sleep entry of the device's Settings menu, where Lyrion lists it."""
    return {
        "text": devicetexts.text("device.sleep"),
        "icon": "html/images/ma_sleep.png",
        "id": "settingsSleep",
        "node": "settings",
        "weight": 65,
        "actions": {"go": {"player": 0, "cmd": ["sleepsettings"]}},
    }


# the times the Sleep menu offers, in minutes
MENU_MINUTES = (15, 30, 45, 60, 90)

# sounds of Sounds & Effects to fall asleep to, with the timer that fades them out
FALL_ASLEEP_SOUNDS = (
    ("natural/rain_outside.mp3", "Rain"),
    ("natural/ocean_surf.mp3", "Ocean Surf"),
    ("natural/babbling_brook.mp3", "Babbling Brook"),
    ("natural/fire.mp3", "Fire"),
)
FALL_ASLEEP_MINUTES = 30


def menu(remaining: int) -> dict[str, Any]:
    """
    Return the Sleep menu of a device.

    :param remaining: The seconds left on the device's sleep timer, 0 when none runs.
    """
    rows: list[dict[str, Any]] = []
    if remaining:
        rows.append(
            {
                "text": devicetexts.text("device.sleeping_in", _minutes(remaining)),
                "style": "itemNoAction",
                "actions": {"go": {"player": 0, "cmd": ["jiveblankcommand"]}},
            }
        )
        rows.append(_row(devicetexts.text("device.cancel_sleep"), 0))
    rows.extend(
        _row(devicetexts.text("device.sleep_in_minutes", minutes), minutes * 60)
        for minutes in MENU_MINUTES
    )
    rows.extend(
        _row(
            devicetexts.text("device.fall_asleep_to", title, FALL_ASLEEP_MINUTES),
            FALL_ASLEEP_MINUTES * 60,
            path,
        )
        for path, title in FALL_ASLEEP_SOUNDS
    )
    return {"count": len(rows), "offset": 0, "item_loop": rows}


def _row(text: str, seconds: int, sound: str | None = None) -> dict[str, Any]:
    params: dict[str, Any] = {"seconds": seconds, **({"sound": sound} if sound else {})}
    return {
        "text": text,
        "actions": {
            "go": {
                "player": 0,
                "cmd": ["sleep"],
                "params": params,
                "nextWindow": "nowPlaying" if sound else "parent",
            }
        },
    }


def _minutes(seconds: int) -> str:
    minutes = max(1, round(seconds / 60))
    if minutes == 1:
        return devicetexts.text("device.one_minute")
    return devicetexts.text("device.minutes", minutes)
