"""Constants for the Squeezelite player provider."""

from __future__ import annotations

from aioslimproto.models import PlayerState as SlimPlayerState
from aioslimproto.models import VisualisationType as SlimVisualisationType
from music_assistant_models.config_entries import ConfigEntry, ConfigValueOption
from music_assistant_models.enums import ConfigEntryType, PlaybackState, RepeatMode

CONF_CLI_TELNET_PORT = "cli_telnet_port"
CONF_CLI_JSON_PORT = "cli_json_port"
CONF_DISCOVERY = "discovery"
CONF_PORT = "port"
DEFAULT_SLIMPROTO_PORT = 3483
CONF_DISPLAY = "display"
CONF_VISUALIZATION = "visualization"
CONF_STORED_VOLUME = "stored_volume"
CONF_STORED_MUTED = "stored_muted"
CONF_STORED_POWER = "stored_power"
# category for caching previous player state (bumped to invalidate old format)
CACHE_CATEGORY_PREV_STATE = 1

# a Squeezebox Radio and a Boom have six preset buttons; every other player gets ten presets
SIX_PRESET_MODELS = frozenset({"baby", "boom"})
# the players whose display the server draws (a Boom, Squeezebox 2/3, Transporter); it is on by default for them
SERVER_DISPLAY_MODELS = frozenset(
    {"squeezebox2", "transporter", "boom", "softsqueeze", "softsqueeze3", "softboom"}
)
# A button of a Boom's front panel (Lyrion's IR/Front_Panel.ir) sends 0x0001<key> when pressed, again every 125 ms while
# it is held, and 0x0002<key> when it is let go; a press this long (ms) is held, as Lyrion's $IRHOLDTIME
BUTTON_PRESSED = 0x1
BUTTON_RELEASED = 0x2
FRONT_PANEL_REW = 0x10
FRONT_PANEL_FWD = 0x11
FRONT_PANEL_PRESETS = {0x23 + index: index + 1 for index in range(6)}
HOLD_MS = 900

DEFAULT_PLAYER_VOLUME = 20
DEFAULT_VISUALIZATION = SlimVisualisationType.NONE

STATE_MAP = {
    SlimPlayerState.BUFFERING: PlaybackState.PLAYING,
    SlimPlayerState.BUFFER_READY: PlaybackState.PLAYING,
    SlimPlayerState.PAUSED: PlaybackState.PAUSED,
    SlimPlayerState.PLAYING: PlaybackState.PLAYING,
    SlimPlayerState.STOPPED: PlaybackState.IDLE,
}

REPEATMODE_MAP = {RepeatMode.OFF: 0, RepeatMode.ONE: 1, RepeatMode.ALL: 2}
REPEATMODE_BY_LMS_VALUE = {str(value): mode for mode, value in REPEATMODE_MAP.items()}

CONF_ENTRY_DISPLAY = ConfigEntry(
    key=CONF_DISPLAY,
    type=ConfigEntryType.BOOLEAN,
    default_value=False,
    required=False,
    advanced=True,
)
CONF_ENTRY_VISUALIZATION = ConfigEntry(
    key=CONF_VISUALIZATION,
    type=ConfigEntryType.STRING,
    default_value=DEFAULT_VISUALIZATION.value,
    options=[
        ConfigValueOption(x.value, title=x.name.replace("_", " ").title())
        for x in SlimVisualisationType
    ],
    required=False,
    advanced=True,
    depends_on=CONF_DISPLAY,
)
