"""
Music Services and Recommended: browsing the music services (Tidal, Apple Music, a radio service, the files) from the device.

The menus follow Music Assistant's own Browse, the tree its web interface shows: each service's folders come from
mass.music.browse(), which uses the service's own endpoints, through its throttler and cache. An album, playlist, artist or
podcast opens with the service's endpoint for its tracks, albums or episodes, and a service's Search uses Music Assistant's
search on that service only. Nothing walks a service's catalogue; each listing is one page of at most PAGE_LIMIT rows. Playing
goes through playlistcontrol with the item's uri, as a radio station or a playlist track of the library does.

Recommended lists the rows of Music Assistant's home page (recently played, new albums, the services' mixes), each opened
through the same Browse under discover://. The row names are the ones the services give, in English.
"""

from __future__ import annotations

import hashlib
import logging
from collections import OrderedDict
from typing import TYPE_CHECKING, Any

from music_assistant_models.enums import ImageType, MediaType, ProviderFeature
from music_assistant_models.media_items import BrowseFolder

from music_assistant.helpers.uri import parse_uri

from . import devicetexts

if TYPE_CHECKING:
    from music_assistant.mass import MusicAssistant

LOGGER = logging.getLogger(__name__)

MODE_FOLDER = "service"
MODE_ITEM = "service_item"
MODE_SEARCH = "service_search"
MODE_RECOMMENDED = "recommended"
MODES = (MODE_FOLDER, MODE_ITEM, MODE_SEARCH, MODE_RECOMMENDED)
# the browse scheme of Music Assistant's recommendation rows
DISCOVER_SCHEME = "discover"
# the most rows one listing shows
PAGE_LIMIT = 500
SEARCH_LIMIT = 10
SEARCH_MIN_LENGTH = 2
# the pictures of the listed items, by the key in their icon path: only pictures listed here are served, and the oldest
# go first; after a restart a device asks again and gets the placeholder until the listing is opened once more
PICTURE_PREFIX = "pic-"
PICTURE_LIMIT = 5000
_pictures: OrderedDict[str, tuple[str, str]] = OrderedDict()
# what a row opens instead of playing
# menu icons in static/ (Material Design Icons, see static/ma_icons_LICENSE.txt)
ICON_MUSIC_SERVICES = "html/images/ma_musicservices.png"
ICON_RECOMMENDED = "html/images/ma_recommended.png"
ICON_SEARCH = "html/images/ma_search.png"
ICON_PLAY_ALL = "html/images/ma_playall.png"
CONTAINERS = (MediaType.ALBUM, MediaType.PLAYLIST, MediaType.ARTIST, MediaType.PODCAST)


def menu_item() -> dict[str, Any]:
    """Return the Music Services entry of My Music."""
    return {
        "node": "myMusic",
        "id": "myMusicServices",
        "text": devicetexts.text("device.music_services"),
        "homeMenuText": devicetexts.text("device.music_services"),
        "icon": ICON_MUSIC_SERVICES,
        "weight": 85,
        "actions": {
            "go": {
                "cmd": ["browselibrary", "items"],
                "params": {"menu": 1, "mode": MODE_FOLDER, "path": "root"},
            }
        },
    }


def recommended_item() -> dict[str, Any]:
    """Return the Recommended entry of the home menu."""
    return {
        "node": "home",
        "id": "maRecommended",
        "text": devicetexts.text("device.recommended"),
        "homeMenuText": devicetexts.text("device.recommended"),
        "icon": ICON_RECOMMENDED,
        "weight": 12,
        "actions": {
            "go": {
                "cmd": ["browselibrary", "items"],
                "params": {"menu": 1, "mode": MODE_RECOMMENDED},
            }
        },
    }


async def listing(
    mass: MusicAssistant, mode: str, kwargs: dict[str, Any], index: int, quantity: int | None
) -> dict[str, Any]:
    """
    Answer a browselibrary request of the Music Services menus.

    :param mass: The Music Assistant instance.
    :param mode: One of MODES.
    :param kwargs: The request's parameters: "path" for a folder, "uri" for an item, "provider" and "search" for a search.
    :param index: Offset of the first row asked for.
    :param quantity: Number of rows asked for, or None for all.
    """
    try:
        if mode == MODE_FOLDER:
            rows = await _folder_rows(mass, str(kwargs.get("path") or "root"))
        elif mode == MODE_RECOMMENDED:
            rows = await _recommended_rows(mass)
        elif mode == MODE_ITEM:
            rows = await _item_rows(mass, str(kwargs.get("uri", "")))
        else:
            rows = await _search_rows(
                mass, str(kwargs.get("provider", "")), str(kwargs.get("search", ""))
            )
    except Exception as err:  # noqa: BLE001 - a service that fails must leave a readable menu
        LOGGER.warning("Music Services: %s %s failed: %s", mode, kwargs, err)
        rows = [_message_row(devicetexts.text("device.not_available"))]
    if not rows:
        rows = [_message_row(devicetexts.text("device.service_empty"))]
    end = len(rows) if quantity is None else index + quantity
    return {
        "count": len(rows),
        "offset": index,
        "window": {
            "windowStyle": "icon_list" if any("icon" in row for row in rows) else "text_list"
        },
        "item_loop": rows[index:end],
    }


async def _folder_rows(mass: MusicAssistant, path: str) -> list[dict[str, Any]]:
    entries = await mass.music.browse(path, limit=PAGE_LIMIT)
    rows = [_search_row(path)] if _is_searchable_service_root(mass, path) else []
    rows.extend(row for entry in entries if (row := _entry_row(mass, entry)) is not None)
    return rows


async def _recommended_rows(mass: MusicAssistant) -> list[dict[str, Any]]:
    rows = []
    for row in await mass.music.recommendations.get_recommendations():
        if not row.enabled_by_default:
            continue
        text = str(row.name)
        source = mass.get_provider(row.provider) if row.provider != "library" else None
        if source is not None and (source_name := str(source.name or "")):
            text = f"{text}\n{source_name}"
        go_row = _go_row(
            text, {"mode": MODE_FOLDER, "path": f"{DISCOVER_SCHEME}://{row.provider}/{row.item_id}"}
        )
        rows.append({**go_row, "icon": ICON_RECOMMENDED})
    return rows


async def _item_rows(mass: MusicAssistant, uri: str) -> list[dict[str, Any]]:
    media_type, provider, item_id = await parse_uri(uri)
    if media_type == MediaType.ALBUM:
        children: list[Any] = await mass.music.albums.tracks(item_id, provider, limit=PAGE_LIMIT)
    elif media_type == MediaType.PLAYLIST:
        children = await mass.music.playlists.tracks(item_id, provider, limit=PAGE_LIMIT)
    elif media_type == MediaType.ARTIST:
        children = await mass.music.artists.albums(item_id, provider, limit=PAGE_LIMIT)
    elif media_type == MediaType.PODCAST:
        children = await mass.music.podcasts.episodes(item_id, provider, limit=PAGE_LIMIT)
    else:
        return [_play_row(devicetexts.text("device.play_now"), uri)]
    rows = []
    if media_type in (MediaType.ALBUM, MediaType.PLAYLIST):
        rows.append(_play_row(devicetexts.text("device.play_all"), uri))
    rows.extend(row for child in children if (row := _entry_row(mass, child)) is not None)
    return rows


async def _search_rows(mass: MusicAssistant, provider: str, search: str) -> list[dict[str, Any]]:
    if len(search.strip()) < SEARCH_MIN_LENGTH or not provider:
        return []
    results = await mass.music.search(search, limit=SEARCH_LIMIT, providers=[provider])
    found = [
        *results.artists,
        *results.albums,
        *results.tracks,
        *results.playlists,
        *results.radio,
        *results.podcasts,
        *results.audiobooks,
    ]
    return [row for item in found if (row := _entry_row(mass, item)) is not None]


def _is_searchable_service_root(mass: MusicAssistant, path: str) -> bool:
    """Return whether the path is the top of one service that can be searched."""
    if "://" not in path:
        return False
    instance, sub_path = path.split("://", 1)
    if sub_path:
        return False
    provider = mass.get_provider(instance)
    return provider is not None and ProviderFeature.SEARCH in getattr(
        provider, "supported_features", ()
    )


def picture(key: str) -> tuple[str, str] | None:
    """
    Return the address and provider of a listed item's picture, None for a key this server did not hand out.

    :param key: The key from the icon path, e.g. "pic-3f2a...".
    """
    return _pictures.get(key)


def _picture_icon(mass: MusicAssistant, entry: Any) -> str | None:
    """Return the icon path of an entry's picture, None when it has none."""
    images = list(getattr(getattr(entry, "metadata", None), "images", None) or [])
    if (image := getattr(entry, "image", None)) is not None:
        images.append(image)
    chosen = next((image for image in images if image.type == ImageType.THUMB), None)
    if chosen is None:
        return None
    address = mass.metadata.get_image_url(chosen, prefer_proxy=not chosen.remotely_accessible)
    if not address:
        return None
    digest = hashlib.sha1(
        f"{chosen.provider}|{address}".encode(), usedforsecurity=False
    ).hexdigest()
    key = f"{PICTURE_PREFIX}{digest[:24]}"
    _pictures[key] = (address, str(chosen.provider))
    _pictures.move_to_end(key)
    while len(_pictures) > PICTURE_LIMIT:
        _pictures.popitem(last=False)
    # the same "music/<id>/cover.jpg" path as the library's covers (see browselibrary.cover_icon)
    return f"music/{key}/cover.jpg"


def _entry_row(mass: MusicAssistant, entry: Any) -> dict[str, Any] | None:
    """Return the row of a folder or a media item; None for the entry that leads back up, as the device has Back."""
    name = str(getattr(entry, "name", "") or "")
    if isinstance(entry, BrowseFolder):
        if name == ".." or not entry.path:
            return None
        row = _go_row(name, {"mode": MODE_FOLDER, "path": entry.path})
    else:
        uri = getattr(entry, "uri", None)
        if not uri:
            return None
        text = name
        if artist := getattr(entry, "artist_str", ""):
            text = f"{name}\n{artist}"
        if getattr(entry, "media_type", None) in CONTAINERS:
            row = _go_row(text, {"mode": MODE_ITEM, "uri": uri})
        else:
            row = _play_row(text, uri)
    if icon := _picture_icon(mass, entry):
        row["icon"] = icon
    return row


def _search_row(path: str) -> dict[str, Any]:
    """Return the row that searches the service at the top of path."""
    return {
        "text": devicetexts.text("device.search"),
        "icon": ICON_SEARCH,
        "input": {"len": SEARCH_MIN_LENGTH},
        "actions": {
            "go": {
                "cmd": ["browselibrary", "items"],
                "params": {
                    "menu": 1,
                    "mode": MODE_SEARCH,
                    "provider": path.split("://", 1)[0],
                    "search": "__TAGGEDINPUT__",
                },
            }
        },
    }


def _go_row(text: str, params: dict[str, Any]) -> dict[str, Any]:
    return {
        "text": text,
        "actions": {"go": {"cmd": ["browselibrary", "items"], "params": {"menu": 1, **params}}},
    }


def _play_row(text: str, uri: str) -> dict[str, Any]:
    """Return a row that plays the item now; held (add), it adds it to the queue."""

    def control(cmd: str) -> dict[str, Any]:
        return {
            "player": 0,
            "cmd": ["playlistcontrol"],
            "params": {"cmd": cmd, "uri": uri},
            "nextWindow": "nowPlaying",
        }

    add = control("add")
    add.pop("nextWindow")
    return {
        "text": text,
        "icon": ICON_PLAY_ALL,
        "type": "audio",
        "actions": {"go": control("load"), "play": control("load"), "add": add, "add-hold": add},
    }


def _message_row(text: str) -> dict[str, Any]:
    return {
        "text": text,
        "style": "itemNoAction",
        "actions": {"go": {"player": 0, "cmd": ["jiveblankcommand"]}},
    }
