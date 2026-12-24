"""
Applets the squeezelite provider offers to the devices through their Applet Installer.

A SqueezePlay or JiveLite device (Squeezebox Radio, Touch, Controller, piCorePlayer) asks its server for the applets it can install
with the request "jiveapplets"; the answer lists each applet with a version, the address of its zip file and the checksum of that
file. Logitech Media Server answers from the repositories its plugins add. This provider answers with its own applets, whose zip
files are in static/applets/ and are served from the same web server as the menus, and with those of Lyrion's extension index
that fit the device (see lyrionapplets.py).
"""

from __future__ import annotations

import asyncio
import hashlib
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

from aiohttp import web

from . import lyrionapplets

if TYPE_CHECKING:
    from music_assistant.mass import MusicAssistant

APPLET_DIR = (Path(__file__).parent / "static" / "applets").resolve()
APPLET_ROUTE = "/applets/{filename}"
_ZIP_NAME = re.compile(r"^[A-Za-z0-9_.-]+\.zip$")

# what the Applet Installer lists for each zip in static/applets/ (by file name)
APPLETS: dict[str, dict[str, str]] = {
    "FontReplacer.zip": {
        "name": "FontReplacer",
        "title": "Font Replacer (international characters)",
        "version": "1.5",
        "creator": "Ben Klaas, with JiveLite support",
        "desc": (
            "Shows Chinese, Japanese and Korean characters, which the standard font cannot draw. It replaces the standard FreeSans "
            "font with a merged FreeSans and DroidSansFallback font (about 8 MB). After installing, choose Font Replacer on the "
            "home menu; the device restarts. On a piCorePlayer the fonts are kept in its settings backup. A Squeezebox Radio, Touch "
            "or Controller has little free memory: use at your own risk."
        ),
    },
    "MaDeviceStatus.zip": {
        "name": "MaDeviceStatus",
        "title": "Device status for Music Assistant",
        "version": "1.1",
        "creator": "Music Assistant",
        "desc": "Reports memory, signal and battery to Music Assistant.",
    },
    # Nornode's lms-ha-screensaver, MIT license (LICENSE.txt in the zip); answered by hascreensaver.py
    "HAScreenSaver.zip": {
        "name": "HAScreenSaver",
        "title": "Home Assistant Clock",
        "version": "2.1.0",
        "creator": "Nornode (lms-ha-screensaver, MIT license)",
        "desc": (
            "A screensaver with a large clock, the weather, up to four sensors, a banner for an open door or window and the "
            "next alarm. It shows the Home Assistant entities that carry the HA Extras label, read through Music Assistant's "
            "Home Assistant plugin. After installing, choose Home Assistant Clock in Settings > Screensavers."
        ),
    },
}


def _sha1(path: Path) -> str:
    return hashlib.sha1(path.read_bytes(), usedforsecurity=False).hexdigest()


async def reply(mass: MusicAssistant, target: str = "", version: str = "") -> dict[str, Any]:
    """
    Return the answer to a "jiveapplets" request.

    It holds one entry for each applet of this provider whose zip file is there, and the applets of Lyrion's extension index
    that fit the device, unless this provider has one of the same name.

    :param mass: The Music Assistant instance.
    :param target: The machine of the device, as in its request.
    :param version: The firmware version of the device, as in its request.
    """
    items: list[dict[str, Any]] = []
    for filename, details in APPLETS.items():
        path = APPLET_DIR / filename
        if not path.is_file():
            continue
        items.append(
            {
                **details,
                # relative to the web server the question was asked of, which is this one
                "relurl": APPLET_ROUTE.format(filename=filename),
                "sha": await asyncio.to_thread(_sha1, path),
            }
        )
    own = {item["name"] for item in items}
    items.extend(
        applet
        for applet in await lyrionapplets.offered(mass, target, version)
        if applet["name"] not in own
    )
    return {"count": len(items), "item_loop": items}


async def serve(request: web.Request) -> web.StreamResponse:
    """
    Serve the zip file of an applet from static/applets/.

    Only the names in APPLETS are served, so a request cannot reach any other file.

    :param request: The web request.
    """
    filename = request.match_info.get("filename", "")
    path = APPLET_DIR / filename
    if filename not in APPLETS or not _ZIP_NAME.match(filename) or not path.is_file():
        raise web.HTTPNotFound
    return web.FileResponse(path, headers={"Content-Type": "application/zip"})
