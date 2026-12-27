"""Other programs, each behind its own key."""

from __future__ import annotations

from typing import Any

from pydantic import Field

from deskdot.engine import register
from deskdot.gfx import Frame, draw_marquee

from .base import HomelabSettings, KeyedApp, secret
from .draw import AMBER, GREEN, GREY, TRACK, WHITE, short_speed


class DownloadsSettings(HomelabSettings):
    url: str = Field("", max_length=80, title="qBittorrent address", description="e.g. http://qbit.local:8080")
    key: str = secret("API key", "qBittorrent 5.2 or newer: Options > Web UI > API key")


class WatchingSettings(HomelabSettings):
    url: str = Field("", max_length=80, title="Jellyfin address", description="e.g. http://jellyfin.local:8096")
    key: str = secret("API key", "Jellyfin: Dashboard > API Keys")


@register
class HomelabDownloads(KeyedApp):
    id = "homelab_downloads"
    name = "Homelab Downloads"
    description = "What qBittorrent is downloading: name, total speed and progress."
    icon = "download"
    category = "data"
    uses = ("homelab_qbittorrent",)
    source = "homelab_qbittorrent"
    title = "downloads"
    Settings = DownloadsSettings

    def item(self, f: Frame, t: float, it: dict[str, Any], items: list[dict[str, Any]]) -> None:
        draw_marquee(f, it["name"], t, 1, 9, 30, WHITE, speed=8.0)
        f.text_center(17, short_speed(sum(i["speed"] for i in items)), GREEN)
        f.text(1, 25, f"{it['progress'] * 100:.0f}%", GREY)
        f.bar(18, 26, 13, 3, it["progress"], GREEN if it["speed"] else AMBER, track=TRACK)


@register
class HomelabWatching(KeyedApp):
    id = "homelab_watching"
    name = "Homelab Watching"
    description = "Who is watching Jellyfin right now, and what."
    icon = "clapperboard"
    category = "media"
    uses = ("homelab_jellyfin",)
    source = "homelab_jellyfin"
    title = "watching"
    Settings = WatchingSettings

    def item(self, f: Frame, t: float, it: dict[str, Any], items: list[dict[str, Any]]) -> None:
        color = AMBER if it["paused"] else GREEN
        draw_marquee(f, it["name"], t, 1, 9, 30, WHITE, speed=8.0)
        draw_marquee(f, it["user"], t, 1, 17, 30, color, speed=8.0)
        f.bar(1, 26, 30, 3, it["progress"], color, track=TRACK)
