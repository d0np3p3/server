"""
Applets from the extension repository of Lyrion Music Server, offered through the Applet Installer of a device.

Lyrion keeps a public index of the applets community authors made for SqueezePlay and JiveLite devices. This module reads that
index and offers each applet that fits the device asking, by its machine ("baby" for a Radio, "fab4" for a Touch, "jive" for a
Controller, "jivelite" for a piCorePlayer) and its firmware version, as Lyrion does. Only the index is read: the device fetches
the zip file of an applet itself from its author's address, and checks it against the checksum in the index.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import TYPE_CHECKING, Any
from xml.etree.ElementTree import ParseError

import aiohttp
from defusedxml.ElementTree import fromstring as parse_xml

from .sounds import read_limited

if TYPE_CHECKING:
    from xml.etree.ElementTree import Element

    from music_assistant.mass import MusicAssistant

LOGGER = logging.getLogger(__name__)

INDEX_URL = (
    "https://raw.githubusercontent.com/LMS-Community/lms-plugin-repository/master/extensions.xml"
)
REFRESH_SECONDS = 24 * 3600
RETRY_SECONDS = 15 * 60
FETCH_TIMEOUT_SECONDS = 15
MAX_INDEX_BYTES = 4 * 1024 * 1024

# these do nothing without a plugin of their own on a Lyrion server
NEEDS_LYRION_PLUGIN = frozenset({"InformationScreen", "LicenseManager"})

_DETAIL_FIELDS = ("name", "version", "creator", "email", "sha")
_WILDCARD = 10**9


class _Index:
    """The applets of the index, as last read."""

    def __init__(self) -> None:
        self.applets: list[dict[str, str]] = []
        self.next_fetch_at = 0.0
        self.lock = asyncio.Lock()


_index = _Index()


async def offered(mass: MusicAssistant, target: str, version: str) -> list[dict[str, str]]:
    """
    Return the entries of the Applet Installer for the applets of Lyrion's index that fit a device.

    An index that cannot be read gives no entries; the device still gets the applets of this provider.

    :param mass: The Music Assistant instance, for its web session.
    :param target: The machine of the device, as it names itself in its request.
    :param version: The firmware version of the device, as in its request.
    """
    await _refresh(mass)
    return fitting(_index.applets, target, version)


def fitting(index: list[dict[str, str]], target: str, version: str) -> list[dict[str, str]]:
    """
    Return the applets of an index that fit a device, one of each name, the newest.

    :param index: The applets, as read from the index.
    :param target: The machine of the device.
    :param version: The firmware version of the device.
    """
    chosen: dict[str, dict[str, str]] = {}
    for applet in index:
        if applet["name"] in NEEDS_LYRION_PLUGIN:
            continue
        if not target_fits(target, applet.get("target", "")):
            continue
        if not version_fits(version, applet.get("minTarget", ""), applet.get("maxTarget", "")):
            continue
        current = chosen.get(applet["name"])
        if current is None or _numbers(applet["version"], 0) > _numbers(current["version"], 0):
            chosen[applet["name"]] = applet
    return [_entry(applet) for applet in chosen.values()]


def parse(content: bytes) -> list[dict[str, str]]:
    """
    Return the applets of the index, each with its attributes and its English title and description.

    :param content: The index as fetched.
    :raises ParseError: When it is not XML.
    """
    root = parse_xml(content)
    applets: list[dict[str, str]] = []
    section = root.find("applets")
    if section is None:
        return applets
    for element in section.findall("applet"):
        applet = dict(element.attrib)
        if (
            not applet.get("name")
            or not applet.get("url")
            or not applet.get("sha")
            or not applet.get("version")
        ):
            continue
        applet["title"] = _english_text(element, "title") or applet["name"]
        applet["desc"] = _english_text(element, "desc")
        applets.append(applet)
    return applets


def target_fits(target: str, targets: str) -> bool:
    """
    Return whether a device's machine is among those an applet is for.

    :param target: The machine of the device.
    :param targets: The machines the applet is for, separated by "|"; empty when it is for all.
    """
    return not targets or target in targets.split("|")


def version_fits(version: str, min_version: str, max_version: str) -> bool:
    """
    Return whether a firmware version lies within the versions an applet is for; "*" in either stands for any number.

    :param version: The firmware version of the device.
    :param min_version: The lowest version, empty for no limit.
    :param max_version: The highest version, empty for no limit.
    """
    have = _numbers(version, 0)
    if min_version and have < _numbers(min_version, 0):
        return False
    return not max_version or have <= _numbers(max_version, _WILDCARD)


async def _refresh(mass: MusicAssistant) -> None:
    if time.monotonic() < _index.next_fetch_at:
        return
    async with _index.lock:
        # another request may have read it while this one waited
        if time.monotonic() < _index.next_fetch_at:
            return
        try:
            async with mass.http_session.get(
                INDEX_URL, timeout=aiohttp.ClientTimeout(FETCH_TIMEOUT_SECONDS)
            ) as reply:
                reply.raise_for_status()
                content = await read_limited(reply, MAX_INDEX_BYTES)
            _index.applets = await asyncio.to_thread(parse, content)
            _index.next_fetch_at = time.monotonic() + REFRESH_SECONDS
            LOGGER.debug("Read %s applets from Lyrion's extension index", len(_index.applets))
        except (aiohttp.ClientError, TimeoutError, ParseError, ValueError) as err:
            # a ValueError is XML that is refused as unsafe
            # keep what was read before, and do not ask again with every request
            _index.next_fetch_at = time.monotonic() + RETRY_SECONDS
            LOGGER.warning("Could not read Lyrion's extension index: %s", err)


def _entry(applet: dict[str, str]) -> dict[str, Any]:
    entry: dict[str, Any] = {key: applet[key] for key in _DETAIL_FIELDS if applet.get(key)}
    entry["title"] = applet["title"]
    entry["desc"] = applet["desc"] or applet["title"]
    entry["url"] = applet["url"]
    return entry


def _english_text(element: Element, tag: str) -> str:
    texts = element.findall(tag)
    for text in texts:
        if text.get("lang", "EN").upper() == "EN":
            return " ".join((text.text or "").split())
    return " ".join((texts[0].text or "").split()) if texts else ""


def _numbers(version: str, wildcard: int) -> tuple[int, ...]:
    numbers: list[int] = []
    for part in version.split("."):
        if part.strip() == "*":
            numbers.append(wildcard)
            break
        if not (match := re.match(r"\d+", part.strip())):
            break
        numbers.append(int(match.group()))
    return tuple(numbers)
