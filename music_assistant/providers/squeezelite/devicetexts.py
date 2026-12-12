"""
The texts a device shows from Music Assistant (its menus, rows and messages), in the language of the device.

A SqueezePlay device sends its language with every request, which aioslimproto hands on as SlimCLICommand.language;
Lyrion answers each request in that language, and so does this provider. The provider's own texts are the "device"
texts of its strings.json and are translated like every other text of Music Assistant; the names of the media types
are the ones Music Assistant already has. The language of the request that is being answered is kept in a context
variable, so the menus built for it do not have to pass it on.
"""

from __future__ import annotations

import functools
import json
from contextlib import asynccontextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from music_assistant import MusicAssistant
    from music_assistant.controllers.translations import TranslationController

OWNER = "squeezelite"
_PROVIDER_STRINGS = Path(__file__).parent / "strings.json"
_COMMON_STRINGS = Path(__file__).parents[2] / "strings.json"


class _Language(NamedTuple):
    translations: TranslationController
    locale: str | None


_LANGUAGE: ContextVar[_Language | None] = ContextVar("squeezelite_device_language", default=None)


def device_locale(language: str, available: set[str]) -> str | None:
    """
    Return the Music Assistant locale for the language a device sent, or None for English.

    :param language: The Accept-Language of the device (SqueezePlay: its locale in lowercase, as "de").
    :param available: The locales Music Assistant has translations for.
    """
    first = language.split(",", 1)[0].split(";", 1)[0].strip().replace("-", "_")
    base, _, region = first.partition("_")
    candidates = (f"{base.lower()}_{region.upper()}" if region else "", base.lower())
    return next((locale for locale in candidates if locale and locale in available), None)


@asynccontextmanager
async def speaking(mass: MusicAssistant, language: str) -> AsyncIterator[None]:
    """
    Answer the enclosed request in the language of the device that sent it.

    :param mass: The Music Assistant instance.
    :param language: The Accept-Language of the device, "" when it sent none.
    """
    if not language:
        # a request without a language (Home Assistant, the telnet CLI) is answered in English
        yield
        return
    translations = mass.translations
    locale = device_locale(language, translations.available_locales)
    if locale:
        await translations.ensure_locale_loaded(locale)
    token = _LANGUAGE.set(_Language(translations, locale))
    try:
        yield
    finally:
        _LANGUAGE.reset(token)


def text(key: str, *params: object) -> str:
    """
    Return a text in the language of the device that is being answered, in English outside a request.

    :param key: The key of the text: "device.<name>" for a text of this provider, "media...." for one of Music Assistant.
    :param params: The values of its placeholders {0}, {1} and so on.
    """
    values = [str(param) for param in params]
    language = _LANGUAGE.get()
    if language is not None:
        translated = language.translations.get_translation(
            key, language.locale, owner=OWNER, params=values
        )
        if isinstance(translated, str):
            return translated
    english = _english_texts().get(key, key)
    try:
        return english.format(*values)
    except IndexError, KeyError, ValueError:
        return english


@functools.cache
def _english_texts() -> dict[str, str]:
    """Return the English texts by key, read from the strings.json files."""
    texts: dict[str, str] = {}
    for path, sections in ((_PROVIDER_STRINGS, ("device",)), (_COMMON_STRINGS, ("media",))):
        strings = json.loads(path.read_text(encoding="utf-8"))
        for section in sections:
            _flatten(strings.get(section, {}), section, texts)
    return texts


def _flatten(node: Any, prefix: str, into: dict[str, str]) -> None:
    """Add the texts of a nested strings.json section to a flat dict, with dotted keys."""
    if isinstance(node, str):
        into[prefix] = node
    elif isinstance(node, dict):
        for name, child in node.items():
            _flatten(child, f"{prefix}.{name}", into)
