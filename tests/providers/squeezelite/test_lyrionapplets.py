"""Tests for the applets of Lyrion's extension index, as offered to a device's Applet Installer."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import aiohttp
import pytest

from music_assistant.providers.squeezelite import lyrionapplets

INDEX = b"""<?xml version="1.0"?>
<extensions>
  <applets>
    <applet name="LineInButton" creator="Indifference_Engine" minTarget="7.4" maxTarget="*" sha="aa" target="baby"
        url="http://example.org/LineInButton.zip" version="1.01">
      <desc lang="EN">Enables the radio's
          line input.</desc>
      <title lang="EN">Line-In Button</title>
    </applet>
    <applet name="DisplayOff" minTarget="7.7" maxTarget="*" sha="bb" target="fab4" url="http://example.org/DisplayOff.zip"
        version="0.1">
      <title lang="EN">Display Off</title>
    </applet>
    <applet name="CustomClock" minTarget="7.4" maxTarget="*" sha="cc" url="http://example.org/CustomClock-2.12.zip"
        version="2.12.140">
      <title lang="EN">Custom Clock</title>
    </applet>
    <applet name="CustomClock" minTarget="0.1" maxTarget="*" sha="dd" target="jive|fab4|baby"
        url="http://example.org/CustomClock_2_29_3.zip" version="2.29.3">
      <title lang="EN">Custom Clock</title>
    </applet>
    <applet name="Weather" minTarget="7.0" maxTarget="7.*" sha="ee" url="http://example.org/Weather.zip" version="1.0">
      <title lang="EN">Weather</title>
    </applet>
    <applet name="InformationScreen" minTarget="7.4" maxTarget="*" sha="ff" url="http://example.org/Info.zip" version="1.0">
      <title lang="EN">Information Screen</title>
    </applet>
    <applet name="NoChecksum" url="http://example.org/NoChecksum.zip" version="1.0">
      <title lang="EN">No checksum</title>
    </applet>
  </applets>
  <plugins/>
</extensions>
"""


def _names(entries: list[dict[str, Any]]) -> set[str]:
    return {entry["name"] for entry in entries}


def test_a_radio_gets_what_is_for_a_radio_or_for_any_device() -> None:
    """Applets for another machine, for older firmware or needing a Lyrion plugin are left out."""
    entries = lyrionapplets.fitting(lyrionapplets.parse(INDEX), "baby", "8.0.1.1382")
    assert _names(entries) == {"LineInButton", "CustomClock"}


def test_a_touch_gets_its_own_applets() -> None:
    """A Touch names itself fab4; on firmware 7.8 the Weather applet, made for 7.x, fits too."""
    entries = lyrionapplets.fitting(lyrionapplets.parse(INDEX), "fab4", "7.8.0.1234")
    assert _names(entries) == {"DisplayOff", "CustomClock", "Weather"}


def test_of_two_applets_of_one_name_the_newest_is_offered() -> None:
    """The index has Custom Clock twice; the device can only install one."""
    entries = lyrionapplets.fitting(lyrionapplets.parse(INDEX), "baby", "7.7.3.16676")
    clocks = [entry for entry in entries if entry["name"] == "CustomClock"]
    assert [clock["version"] for clock in clocks] == ["2.29.3"]
    assert clocks[0]["url"] == "http://example.org/CustomClock_2_29_3.zip"


def test_an_entry_holds_what_the_applet_installer_reads() -> None:
    """Name, version, title, description, creator, the address of the zip and its checksum."""
    entries = lyrionapplets.fitting(lyrionapplets.parse(INDEX), "baby", "7.7.3.16676")
    line_in = next(entry for entry in entries if entry["name"] == "LineInButton")
    assert line_in == {
        "name": "LineInButton",
        "version": "1.01",
        "creator": "Indifference_Engine",
        "sha": "aa",
        "title": "Line-In Button",
        "desc": "Enables the radio's line input.",
        "url": "http://example.org/LineInButton.zip",
    }


@pytest.mark.parametrize(
    ("version", "minimum", "maximum", "fits"),
    [
        ("7.7.3.16676", "7.4", "*", True),
        ("7.7.3.16676", "7.8.*", "9.0.1.17084", False),
        ("8.0.1.1382", "7.0", "7.*", False),
        ("7.9.1.5", "7.0", "7.*", True),
        ("8.0.1.1382", "", "*", True),
        ("8.0.1.1382", "7.3", "20.*", True),
    ],
)
def test_a_version_is_checked_against_the_lowest_and_highest(
    version: str, minimum: str, maximum: str, fits: bool
) -> None:
    """A "*" stands for any number."""
    assert lyrionapplets.version_fits(version, minimum, maximum) is fits


async def test_an_index_that_cannot_be_read_offers_nothing_and_is_not_asked_again_at_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The device still gets this provider's applets; the next request does not fetch again."""
    monkeypatch.setattr(lyrionapplets, "_index", lyrionapplets._Index())
    mass = MagicMock()
    mass.http_session.get.side_effect = aiohttp.ClientConnectionError("offline")
    assert await lyrionapplets.offered(mass, "baby", "8.0.1.1382") == []
    assert await lyrionapplets.offered(mass, "baby", "8.0.1.1382") == []
    assert mass.http_session.get.call_count == 1


async def test_the_index_is_read_once_and_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    """Later requests are answered from what was read."""
    monkeypatch.setattr(lyrionapplets, "_index", lyrionapplets._Index())

    async def read_limited(*_: Any) -> bytes:
        return INDEX

    monkeypatch.setattr(lyrionapplets, "read_limited", read_limited)
    reply = MagicMock()
    mass = MagicMock()
    mass.http_session.get.return_value.__aenter__.return_value = reply
    first = await lyrionapplets.offered(mass, "baby", "8.0.1.1382")
    second = await lyrionapplets.offered(mass, "baby", "8.0.1.1382")
    assert _names(first) == _names(second) == {"LineInButton", "CustomClock"}
    assert mass.http_session.get.call_count == 1


async def test_an_index_that_is_refused_as_unsafe_offers_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """XML with entities of its own is refused, and does not break the answer or cause another fetch."""
    monkeypatch.setattr(lyrionapplets, "_index", lyrionapplets._Index())

    async def read_limited(*_: Any) -> bytes:
        return b'<!DOCTYPE x [<!ENTITY a "b">]><extensions>&a;</extensions>'

    monkeypatch.setattr(lyrionapplets, "read_limited", read_limited)
    mass = MagicMock()
    mass.http_session.get.return_value.__aenter__.return_value = MagicMock()
    assert await lyrionapplets.offered(mass, "baby", "8.0.1.1382") == []
    assert await lyrionapplets.offered(mass, "baby", "8.0.1.1382") == []
    assert mass.http_session.get.call_count == 1
