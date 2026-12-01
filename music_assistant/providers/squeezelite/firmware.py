"""
The community firmware for the Squeezebox Radio, Touch and Controller, offered to the devices as Lyrion does.

Lyrion's Community Firmware plugin (github.com/ralph-irving/plugin-CommunityFirmware) only points Lyrion's own firmware
updates (Slim/Utils/Firmware.pm) at Ralph Irving's firmware, stable or beta. This does the same for Music Assistant: when a
device asks the server for its firmware (the firmwareupgrade query it sends on connecting), the firmware for its kind of
device is fetched once, checked against its SHA1 sum, kept in the cache folder and served from the server's web port at
Lyrion's path (/firmware/<file>). The device then offers the update in Settings > Advanced > Software Update, and asks for
it on starting when it is newer than its own, as with Lyrion. A firmware that is still being fetched is offered the next
time the device asks: after it restarts, or after the server does.

The setting is off by default: an update that is cut off can leave a device that no longer starts.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import aiohttp
from aiohttp import web

from .sounds import read_limited

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from music_assistant import MusicAssistant

LOGGER = logging.getLogger(__name__)

CONF_COMMUNITY_FIRMWARE = "community_firmware"
CHANNEL_OFF = "off"
CHANNEL_STABLE = "stable"
CHANNEL_BETA = "beta"
# where the Community Firmware plugin points Lyrion (COMMUNITY_FIRMWARE_REPOSITORY and its beta), in the folder Lyrion
# falls back to
REPOSITORIES = {
    CHANNEL_STABLE: "https://ralph_irving.gitlab.io/lms-community-firmware/update/firmware/latest/",
    CHANNEL_BETA: "https://ralph_irving.gitlab.io/lms-community-firmware-beta/update/firmware/latest/",
}
# the machines of the community firmware: Squeezebox Radio, Touch and Controller
MACHINES = frozenset({"baby", "fab4", "jive"})
ROUTE = "/firmware/{name}"
CACHE_FOLDER = "squeezelite_firmware"
# a firmware file is 15 to 25 MB
MAX_FIRMWARE_BYTES = 64 * 1024 * 1024
FETCH_TIMEOUT_SECONDS = 900
# a device on firmware older than this cannot take a relative address (Lyrion's Bug 6828)
MIN_RELATIVE_URL_REVISION = 1659

_VERSION = re.compile(r"^(\S+)\s+r(\d+)")
_SHA1 = re.compile(r"\b([0-9a-f]{40})\b")


@dataclass(frozen=True)
class Firmware:
    """A firmware of one machine that is ready to be served."""

    machine: str
    version: str
    revision: int
    path: Path

    @property
    def name(self) -> str:
        """Return the name of the firmware file, as the device reads its version from it."""
        return self.path.name


def parse_version(text: str) -> tuple[str, int] | None:
    """
    Return the version and revision of a firmware, None when the text names none.

    :param text: A <machine>.version file, or the version a device reports ("9.0.1 r17084").
    """
    if match := _VERSION.match(text.strip()):
        return match.group(1), int(match.group(2))
    return None


def needs_upgrade(current: str, firmware: Firmware) -> bool:
    """
    Return whether a device needs the firmware, as Lyrion decides it: another version, or an older revision.

    A device with a newer revision of the same version keeps it.

    :param current: The firmware version the device reports.
    :param firmware: The firmware that is offered.
    """
    if (parsed := parse_version(current)) is None:
        return False
    version, revision = parsed
    return version != firmware.version or firmware.revision > revision


class FirmwareStore:
    """The community firmware of one channel (stable or beta), fetched for the machines that ask for it."""

    def __init__(self, mass: MusicAssistant, channel: str) -> None:
        """
        Initialize the firmware store.

        :param mass: The Music Assistant instance.
        :param channel: CHANNEL_STABLE, CHANNEL_BETA, or CHANNEL_OFF to offer no firmware.
        """
        self.mass = mass
        self.channel = channel if channel in REPOSITORIES else CHANNEL_OFF
        self.folder = Path(mass.cache_path) / CACHE_FOLDER
        self._ready: dict[str, Firmware] = {}
        self._fetching: dict[str, asyncio.Task[None]] = {}

    @property
    def enabled(self) -> bool:
        """Return whether community firmware is offered."""
        return self.channel != CHANNEL_OFF

    async def setup(self) -> None:
        """Take the firmware of this channel that was fetched before; with the setting off, remove it all."""
        if not self.enabled:
            await asyncio.to_thread(shutil.rmtree, self.folder, True)
            return
        self._ready = await asyncio.to_thread(self._load_ready)

    def answer(self, machine: str | None, firmware_version: str | None) -> dict[str, Any]:
        """
        Return the answer to a device's firmwareupgrade query, and start fetching its firmware when there is none yet.

        :param machine: The machine of the device (baby, fab4 or jive).
        :param firmware_version: The firmware version the device reports.
        """
        machine = machine or "jive"
        if machine not in MACHINES:
            return {"firmwareUpgrade": 0}
        self.fetch_in_background(machine)
        if (firmware := self._ready.get(machine)) is None:
            return {"firmwareUpgrade": 0}
        result: dict[str, Any] = {
            "firmwareUpgrade": int(needs_upgrade(firmware_version or "", firmware))
        }
        url = f"/firmware/{firmware.name}"
        parsed = parse_version(firmware_version or "")
        if parsed is None or parsed[1] >= MIN_RELATIVE_URL_REVISION:
            result["relativeFirmwareUrl"] = url
        else:
            result["firmwareUrl"] = url
        return result

    def fetch_in_background(self, machine: str) -> None:
        """
        Fetch the newest firmware of a machine, unless it is being fetched.

        :param machine: The machine (baby, fab4 or jive).
        """
        if not self.enabled or machine not in MACHINES:
            return
        task = self._fetching.get(machine)
        if task is None or task.done():
            self._fetching[machine] = self.mass.create_task(self.fetch(machine))

    async def fetch(self, machine: str) -> None:
        """
        Fetch the newest firmware of a machine when it is not in the cache yet; a failure is logged and tried again later.

        :param machine: The machine (baby, fab4 or jive).
        """
        base = REPOSITORIES[self.channel]
        try:
            text = await self._get_text(f"{base}{machine}.version")
            if (parsed := parse_version(text)) is None:
                LOGGER.warning("The %s firmware version file is not readable: %r", machine, text)
                return
            version, revision = parsed
            name = f"{machine}_{version}_r{revision}.bin"
            path = self.folder / self.channel / name
            ready = self._ready.get(machine)
            if ready is not None and ready.path == path:
                return
            if not await asyncio.to_thread(path.is_file):
                LOGGER.info("Fetching the %s community firmware %s r%s", machine, version, revision)
                sha_text = await self._get_text(f"{base}{name}.sha")
                if (sha_match := _SHA1.search(sha_text)) is None:
                    LOGGER.warning("The checksum of %s is not readable", name)
                    return
                content = await self._get_bytes(f"{base}{name}")
                if await asyncio.to_thread(_sha1, content) != sha_match.group(1):
                    LOGGER.warning("The checksum of %s does not match: not offered", name)
                    return
                await asyncio.to_thread(_store, path, content)
            self._ready[machine] = Firmware(machine, version, revision, path)
            LOGGER.info(
                "The %s community firmware %s r%s is offered; a device sees it when it next asks "
                "(after it restarts)",
                machine,
                version,
                revision,
            )
        except (aiohttp.ClientError, TimeoutError, OSError) as err:
            LOGGER.warning("Could not fetch the %s community firmware: %s", machine, err)

    def routes(self) -> dict[str, Callable[[web.Request], Awaitable[web.StreamResponse]]]:
        """Return the web route the devices fetch their firmware from."""

        async def serve(request: web.Request) -> web.StreamResponse:
            name = request.match_info["name"]
            firmware = next((fw for fw in self._ready.values() if fw.name == name), None)
            if firmware is None:
                raise web.HTTPNotFound
            return web.FileResponse(
                firmware.path, headers={"Content-Type": "application/octet-stream"}
            )

        return {ROUTE: serve}

    def _load_ready(self) -> dict[str, Firmware]:
        ready: dict[str, Firmware] = {}
        for path in sorted((self.folder / self.channel).glob("*.bin")):
            match = re.fullmatch(r"([a-z0-9]+)_(\S+)_r(\d+)\.bin", path.name)
            if match is None or match.group(1) not in MACHINES:
                continue
            firmware = Firmware(match.group(1), match.group(2), int(match.group(3)), path)
            known = ready.get(firmware.machine)
            if known is None or firmware.revision > known.revision:
                ready[firmware.machine] = firmware
        return ready

    async def _get_text(self, url: str) -> str:
        async with self.mass.http_session.get(url, timeout=aiohttp.ClientTimeout(60)) as reply:
            reply.raise_for_status()
            return (await read_limited(reply, 64 * 1024)).decode("utf-8", "replace")

    async def _get_bytes(self, url: str) -> bytes:
        async with self.mass.http_session.get(
            url, timeout=aiohttp.ClientTimeout(FETCH_TIMEOUT_SECONDS)
        ) as reply:
            reply.raise_for_status()
            return await read_limited(reply, MAX_FIRMWARE_BYTES)


def _sha1(content: bytes) -> str:
    return hashlib.sha1(content, usedforsecurity=False).hexdigest()


def _store(path: Path, content: bytes) -> None:
    """Write a firmware file, removing the older firmware of the same machine."""
    path.parent.mkdir(parents=True, exist_ok=True)
    machine = path.name.split("_", 1)[0]
    for old in path.parent.glob(f"{machine}_*.bin"):
        if old != path:
            old.unlink(missing_ok=True)
    partial = path.with_suffix(".part")
    partial.write_bytes(content)
    partial.replace(path)
