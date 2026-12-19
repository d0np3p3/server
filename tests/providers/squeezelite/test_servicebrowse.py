"""Tests for Music Services: browsing and searching the music services from the device."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

from music_assistant_models.enums import MediaType, ProviderFeature
from music_assistant_models.media_items import BrowseFolder

from music_assistant.providers.squeezelite import servicebrowse


def _folder(name: str, path: str) -> BrowseFolder:
    return BrowseFolder(item_id=name, provider="tidal--1", path=path, name=name)


def _item(name: str, media_type: MediaType, uri: str, artist: str = "") -> SimpleNamespace:
    return SimpleNamespace(name=name, media_type=media_type, uri=uri, artist_str=artist)


def _mass(entries: list[Any] | None = None, searchable: bool = True) -> MagicMock:
    mass = MagicMock()
    mass.music.browse = AsyncMock(return_value=entries or [])
    features = {ProviderFeature.SEARCH} if searchable else set()
    mass.get_provider.return_value = SimpleNamespace(supported_features=features)
    return mass


def _texts(answer: dict[str, Any]) -> list[str]:
    return [row["text"] for row in answer["item_loop"]]


async def test_the_top_lists_the_services_without_the_way_back() -> None:
    """Each service is a folder; the ".." entry is left out, the device has Back."""
    mass = _mass(
        [_folder("..", "root"), _folder("Tidal", "tidal--1://"), _folder("Files", "fs--1://")]
    )
    answer = await servicebrowse.listing(mass, servicebrowse.MODE_FOLDER, {"path": "root"}, 0, None)
    assert _texts(answer) == ["Tidal", "Files"]
    params = answer["item_loop"][0]["actions"]["go"]["params"]
    assert params == {"menu": 1, "mode": "service", "path": "tidal--1://"}
    mass.music.browse.assert_awaited_once_with("root", limit=servicebrowse.PAGE_LIMIT)


async def test_a_service_starts_with_its_search() -> None:
    """At the top of a service that can be searched, Search comes first."""
    mass = _mass([_folder("Mixes", "tidal--1://mixes")])
    answer = await servicebrowse.listing(
        mass, servicebrowse.MODE_FOLDER, {"path": "tidal--1://"}, 0, None
    )
    assert _texts(answer) == ["Search", "Mixes"]
    search = answer["item_loop"][0]
    assert search["actions"]["go"]["params"]["provider"] == "tidal--1"
    assert search["actions"]["go"]["params"]["search"] == "__TAGGEDINPUT__"


async def test_a_service_without_search_has_no_search_row() -> None:
    """A service with no search endpoint gets none."""
    mass = _mass([_folder("Stations", "radio--1://stations")], searchable=False)
    answer = await servicebrowse.listing(
        mass, servicebrowse.MODE_FOLDER, {"path": "radio--1://"}, 0, None
    )
    assert _texts(answer) == ["Stations"]


async def test_an_album_opens_and_a_track_plays() -> None:
    """Containers open their own listing; a track plays by its uri, and adds when held."""
    mass = _mass(
        [
            _item("Lucky Day", MediaType.ALBUM, "tidal--1://album/7", "Rex"),
            _item("Song", MediaType.TRACK, "tidal--1://track/9", "Rex"),
        ]
    )
    answer = await servicebrowse.listing(
        mass, servicebrowse.MODE_FOLDER, {"path": "tidal--1://new"}, 0, None
    )
    album, track = answer["item_loop"]
    assert album["text"] == "Lucky Day\nRex"
    assert album["actions"]["go"]["params"]["mode"] == "service_item"
    assert track["actions"]["go"]["params"] == {"cmd": "load", "uri": "tidal--1://track/9"}
    assert track["actions"]["add"]["params"] == {"cmd": "add", "uri": "tidal--1://track/9"}


async def test_an_album_lists_play_all_and_its_tracks_from_the_service() -> None:
    """The album's tracks come from the service's own endpoint, one page."""
    mass = _mass()
    mass.music.albums.tracks = AsyncMock(
        return_value=[_item("One", MediaType.TRACK, "tidal--1://track/1")]
    )
    answer = await servicebrowse.listing(
        mass, servicebrowse.MODE_ITEM, {"uri": "tidal--1://album/7"}, 0, None
    )
    assert _texts(answer) == ["Play All", "One"]
    assert answer["item_loop"][0]["actions"]["go"]["params"]["uri"] == "tidal--1://album/7"
    mass.music.albums.tracks.assert_awaited_once_with(
        "7", "tidal--1", limit=servicebrowse.PAGE_LIMIT
    )


async def test_the_search_asks_only_that_service() -> None:
    """Music Assistant's search, limited to the one service."""
    mass = _mass()
    mass.music.search = AsyncMock(
        return_value=SimpleNamespace(
            artists=[_item("Rex", MediaType.ARTIST, "tidal--1://artist/3")],
            albums=[],
            tracks=[_item("Song", MediaType.TRACK, "tidal--1://track/9")],
            playlists=[],
            radio=[],
            podcasts=[],
            audiobooks=[],
        )
    )
    answer = await servicebrowse.listing(
        mass, servicebrowse.MODE_SEARCH, {"provider": "tidal--1", "search": "rex"}, 0, None
    )
    assert _texts(answer) == ["Rex", "Song"]
    mass.music.search.assert_awaited_once_with(
        "rex", limit=servicebrowse.SEARCH_LIMIT, providers=["tidal--1"]
    )


async def test_a_failing_service_leaves_a_readable_menu() -> None:
    """An error becomes a row, not a broken window."""
    mass = _mass()
    mass.music.browse.side_effect = RuntimeError("rate limited")
    answer = await servicebrowse.listing(mass, servicebrowse.MODE_FOLDER, {"path": "x://"}, 0, None)
    assert _texts(answer) == ["Not available"]


async def test_the_rows_are_paged() -> None:
    """The device asks for a window of the rows."""
    mass = _mass([_folder(f"F{index}", f"t://{index}") for index in range(5)])
    answer = await servicebrowse.listing(mass, servicebrowse.MODE_FOLDER, {"path": "t://a"}, 2, 2)
    assert answer["count"] == 5
    assert _texts(answer) == ["F2", "F3"]


async def test_recommended_lists_the_rows_of_the_home_page() -> None:
    """Each enabled row opens through the discover browse; a service's row names the service."""
    mass = _mass()
    mass.get_provider.return_value = SimpleNamespace(name="Tidal", supported_features=set())
    mass.music.recommendations.get_recommendations = AsyncMock(
        return_value=[
            SimpleNamespace(
                provider="library",
                item_id="recent",
                name="Recently played",
                enabled_by_default=True,
            ),
            SimpleNamespace(
                provider="tidal--1", item_id="mix", name="My Mix", enabled_by_default=True
            ),
            SimpleNamespace(
                provider="library", item_id="random", name="Random", enabled_by_default=False
            ),
        ]
    )
    answer = await servicebrowse.listing(mass, servicebrowse.MODE_RECOMMENDED, {}, 0, None)
    assert _texts(answer) == ["Recently played", "My Mix\nTidal"]
    params = answer["item_loop"][1]["actions"]["go"]["params"]
    assert params == {"menu": 1, "mode": "service", "path": "discover://tidal--1/mix"}


async def test_a_listed_item_gets_its_picture_and_only_listed_pictures_are_served(
    monkeypatch: Any,
) -> None:
    """The picture comes with the listing; the icon route serves it, and nothing it did not list."""
    from music_assistant_models.enums import ImageType  # noqa: PLC0415
    from music_assistant_models.media_items import MediaItemImage  # noqa: PLC0415

    from music_assistant.providers.squeezelite import browselibrary as bl  # noqa: PLC0415

    image = MediaItemImage(type=ImageType.THUMB, path="https://img/7.jpg", provider="tidal--1")
    album = _item("Lucky Day", MediaType.ALBUM, "tidal--1://album/7")
    album.image = image
    mass = _mass([album])
    mass.metadata.get_image_url.return_value = "https://img/7.jpg"
    answer = await servicebrowse.listing(
        mass, servicebrowse.MODE_FOLDER, {"path": "t://new"}, 0, None
    )
    assert answer["window"]["windowStyle"] == "icon_list"
    icon = answer["item_loop"][0]["icon"]
    key = icon.split("/")[1]
    assert icon == f"music/{key}/cover.jpg"

    thumbnail = AsyncMock(return_value=b"jpeg")
    monkeypatch.setattr(bl, "_thumbnail", thumbnail)
    assert await bl._real_art(mass, key, 100) == (b"jpeg", False)
    thumbnail.assert_awaited_once_with(mass, "https://img/7.jpg", 100, "tidal--1")
    assert await bl._real_art(mass, "pic-unknown", 100) == (None, True)
