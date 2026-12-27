"""Homelab screens for DeskDot (iDotMatrix 32x32).

Ten apps:
  homelab_status    services up / total from an Uptime Kuma public status page; takes over the panel on an outage
  homelab_internet  latency of one Kuma monitor, with a sparkline; optionally the last Speedtest Tracker result
  homelab_host      CPU / RAM / disk / temperature of a server, read from a small JSON file
  homelab_hosts     the same numbers of two servers side by side
  homelab_disks     health of every disk in %, by server; takes over the panel when one is failing
  homelab_anomaly   high or unusual load, heat or latency; only in the playlist while something is off
  homelab_clock     date, time, temperature outside and one dot per service
  homelab_weather   DeskDot's weather screen with translated conditions
  homelab_downloads what qBittorrent is downloading (API key); skipped in the playlist when idle
  homelab_watching  who is watching Jellyfin (API key); skipped in the playlist when nobody is

Copy this file to DeskDot's `plugins/` folder and restart it.
"""

from __future__ import annotations

import asyncio
import json
import time
import unicodedata
from collections import deque
from datetime import datetime
from pathlib import Path
from statistics import median
from typing import Any
from urllib.parse import quote

from pydantic import Field

from deskdot import providers
from deskdot.apps.weather import Weather, WeatherSettings, temp_color
from deskdot.engine import App, AppSettings, Choice, register
from deskdot.gfx import Frame, draw_marquee, scale
from deskdot.gfx.font import measure
from deskdot.providers.base import Provider

GREEN, RED, AMBER, BLUE = (0, 220, 90), (255, 30, 30), (255, 150, 0), (40, 150, 255)
WHITE, GREY, TRACK = (255, 255, 255), (130, 130, 150), (50, 50, 66)
DOWN, UP, PENDING, MAINTENANCE = 0, 1, 2, 3
STALE_AFTER = 120.0  # seconds without fresh data before a screen says so
SPEED_STALE = 26 * 3600.0  # an older speed test is not worth showing
SUSTAIN = 180.0  # seconds a value must stay high before it counts as an anomaly
BASELINE = 3600.0  # "normal" is the median of this many seconds
BASELINE_MIN = 1200.0  # do not judge "unusual" with less history than this
# Hard drives do not report their health. Hard Disk Sentinel's published default table: every defect takes
# weight % each, up to limit %, and what is left of each one multiplies. https://www.hdsentinel.com/help/en/52_cond.html
# Its seek error rate is left out: Seagate packs other numbers into it.
DISK_WEIGHTS = {"bad": (1, 70), "spin": (3, 60), "events": (0.6, 30), "pending": (0.6, 48), "offline": (1, 70)}
UNUSUAL = {"cpu": 40, "ram": 25, "temp": 15}  # this far above normal is unusual, even below the limits

TEXT = {
    "en": {
        "services": "SERVER", "ok": "ALL OK", "down": "DOWN", "many": "DOWN", "idle": "IDLE", "key": "SET KEY", "badkey": "BAD KEY", "downloads": "TORRENT", "watching": "WATCHING", "net": "INTERNET",
        "nodata": "NO DATA", "setup": "SET URL", "disk": "DSK", "warn": "CHECK", "missing": "NOT FND", "failed": "FAIL", "gone": "GONE",
    },
    "pt": {
        "services": "SERVIDOR", "ok": "TUDO OK", "down": "CAIU", "many": "FORA", "idle": "NADA", "key": "S/ CHAVE", "badkey": "CHAVE X", "downloads": "BAIXANDO", "watching": "VENDO", "net": "INTERNET",
        "nodata": "S/ DADO", "setup": "POR URL", "disk": "HD", "warn": "ATENCAO", "missing": "NAO TEM", "failed": "ERRO", "gone": "FORA",
    },
}  # fmt: skip

DAYS = {
    "en": ("MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN"),
    "pt": ("SEG", "TER", "QUA", "QUI", "SEX", "SAB", "DOM"),
}
CONDITIONS_PT = {
    "CLEAR": "LIMPO", "FAIR": "LIMPO", "PARTLY": "PARCIAL", "CLOUDY": "NUBLADO", "FOG": "NEBLINA",
    "DRIZZLE": "GAROA", "ICY": "GELO", "RAIN": "CHUVA", "HEAVY": "FORTE", "SNOW": "NEVE",
    "SHOWER": "PANCADA", "STORM": "RAIOS",
}  # fmt: skip


def heading_width(text: str) -> int:
    return measure(text, "tiny") - 2 * text.count("I")


def heading(f: Frame, y: int, text: str, color: tuple[int, int, int]) -> None:
    """Centred tiny text; when it would touch the edges, every I becomes a single column."""
    if measure(text, "tiny") <= 31:
        f.text_center(y, text, color)
        return
    x = (32 - heading_width(text)) // 2
    for c in text:
        if c == "I":
            f.vline(x, y, 5, color)
            x += 2
        else:
            f.text(x, y, c, color)
            x += measure(c, "tiny") + 1


def plain(text: str) -> str:
    """The panel fonts are ASCII only: drop accents."""
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().upper().strip()


def parse_kuma(page: dict[str, Any], beats: dict[str, Any]) -> list[dict[str, Any]]:
    """Status page + heartbeat JSON -> [{name, status, ping, history}] in page order."""
    lists = beats.get("heartbeatList") or {}
    out: list[dict[str, Any]] = []
    seen: set[Any] = set()
    for group in page.get("publicGroupList") or []:
        for m in group.get("monitorList") or []:
            if m["id"] in seen:
                continue
            seen.add(m["id"])
            hb = lists.get(str(m["id"])) or []
            out.append(
                {
                    "name": plain(m["name"]),
                    "status": hb[-1]["status"] if hb else PENDING,
                    "ping": hb[-1].get("ping") if hb else None,
                    "history": [b["ping"] for b in hb[-60:] if b.get("ping") is not None],
                }
            )
    return out


class KumaProvider(Provider[dict[str, list[dict[str, Any]]]]):
    """Polls every status page the visible apps asked for. value[url|slug] = monitors."""

    name = "homelab_kuma"
    interval = 20.0
    retry = 10.0

    def __init__(self, hub: Any) -> None:
        super().__init__(hub)
        self.wanted: dict[str, tuple[str, str]] = {}
        self.fresh: dict[str, float] = {}

    def want(self, url: str, slug: str) -> None:
        key = f"{url}|{slug}"
        if url and key not in self.wanted:
            self.wanted[key] = (url.rstrip("/"), quote(slug, safe=""))
            self.refresh()

    async def _one(self, url: str, slug: str) -> list[dict[str, Any]]:
        async def get(path: str) -> dict[str, Any]:
            r = await self.hub.http.get(f"{url}/api/status-page/{path}")
            r.raise_for_status()
            return r.json()

        return parse_kuma(*await asyncio.gather(get(slug), get(f"heartbeat/{slug}")))

    async def fetch(self) -> dict[str, list[dict[str, Any]]]:
        value = dict(self.value or {})
        items = list(self.wanted.items())
        results = await asyncio.gather(*(self._one(*w) for _, w in items), return_exceptions=True)
        failed: BaseException | None = None
        for (key, _), res in zip(items, results, strict=True):
            if isinstance(res, BaseException):
                failed = res
            else:
                value[key], self.fresh[key] = res, time.time()
        if failed is not None and len(items) == 1:
            raise failed
        return value


class HostProvider(Provider[dict[str, dict[str, Any]]]):
    """Reads small JSON files. value[path] = {cpu, ram, disk, temp, _at}."""

    name = "homelab_hostfile"
    interval = 5.0
    retry = 10.0

    def __init__(self, hub: Any) -> None:
        super().__init__(hub)
        self.wanted: set[str] = set()
        self.history: dict[str, deque[dict[str, Any]]] = {}

    def want(self, path: str) -> None:
        if path and path not in self.wanted:
            self.wanted.add(path)
            self.refresh()

    @staticmethod
    def _read(path: str) -> dict[str, Any] | None:
        try:
            p = Path(path)
            d = json.loads(p.read_text())
            return {**d, "_at": p.stat().st_mtime} if isinstance(d, dict) else None
        except (OSError, ValueError):
            return None

    async def fetch(self) -> dict[str, dict[str, Any]]:
        out = {}
        for path in list(self.wanted):
            d = await asyncio.to_thread(self._read, path)
            if d is not None:
                out[path] = d
                past = self.history.setdefault(path, deque(maxlen=1000))
                if not past or past[-1]["_at"] != d["_at"]:
                    past.append(d)
        return out


def host_anomalies(past: list[dict[str, Any]], now: float, s: Any) -> list[dict[str, Any]]:
    """What is off in one server's history: [{key, value, normal, red}].

    CPU, RAM and temperature must stay high for SUSTAIN seconds; the value shown is the lowest of that time.
    "High" is over the limit in the settings, or UNUSUAL points over the median of the last BASELINE seconds.
    """
    if not past or now - past[-1]["_at"] > STALE_AFTER:
        return []
    out = []
    start = past[-1]["_at"] - SUSTAIN
    for key in ("temp", "disk", "cpu", "ram"):
        series = [(d["_at"], d[key]) for d in past if isinstance(d.get(key), (int, float))]
        if not series or series[-1][0] != past[-1]["_at"]:
            continue
        warn, crit = (s.temp_warn, s.temp_crit) if key == "temp" else (s.warn, s.crit)
        older = [(at, v) for at, v in series if start - BASELINE <= at < start]
        normal = median(v for _, v in older) if older and start - older[0][0] >= BASELINE_MIN else None
        if key == "disk":  # moves slowly: no need to wait
            low = series[-1][1]
        elif series[0][0] > start:  # not enough history yet
            continue
        else:
            low = min(v for at, v in series if at >= start)
        unusual = key in UNUSUAL and normal is not None and low >= normal + UNUSUAL[key]
        if low >= warn or unusual:
            out.append({"key": key, "value": low, "normal": normal, "red": key in ("temp", "disk") and low >= crit})
    return out


def ping_anomaly(history: list[float]) -> dict[str, Any] | None:
    """The last 3 checks against the ones before: at least 3x and 50 ms slower than normal."""
    if len(history) < 15:
        return None
    normal, recent = median(history[:-3]), min(history[-3:])
    if recent < max(3 * normal, normal + 50):
        return None
    return {"key": "ping", "value": recent, "normal": normal, "red": False}


def disk_health(d: dict[str, Any]) -> int | None:
    """0-100: the life an SSD reports, else worked out from the defects. None when the disk does not answer."""
    if d.get("gone") or d.get("ok") is None:
        return None
    if d.get("life") is not None:
        return int(d["life"])
    health = 100.0
    for key, (weight, limit) in DISK_WEIGHTS.items():
        health *= 1 - min((int(d.get(key) or 0) & 0xFFFF) * weight, limit) / 100
    return int(health + 1e-6)


def disk_color(d: dict[str, Any]) -> tuple[int, int, int]:
    """Red = act now, amber = keep an eye on it. On a hard drive, any new defect is red."""
    health, worse = disk_health(d), bool(d.get("new") or d.get("pending"))
    if d.get("ok") is False:
        return RED
    if health is None:
        return AMBER
    if d.get("life") is not None:  # wear is slow and expected
        return RED if health <= 10 else AMBER if health <= 20 or worse else GREEN
    return RED if health < 50 or worse else AMBER if health < 80 else GREEN


class KeyedProvider(Provider[dict[str, Any]]):
    """One JSON endpoint behind an API key. The key only travels in a header, never in the URL or the log."""

    path: str
    scheme: str
    retry = 30.0

    def __init__(self, hub: Any) -> None:
        super().__init__(hub)
        self.target = ("", "")

    def configure(self, url: str, key: str) -> None:
        target = (url.strip().rstrip("/"), key.strip())
        if target != self.target:
            self.target, self.value, self.updated = target, None, 0.0
            self.refresh()

    def parse(self, data: Any) -> list[dict[str, Any]]:
        raise NotImplementedError

    async def fetch(self) -> dict[str, Any]:
        target = url, key = self.target
        if not url or not key:
            return {"state": "unset", "items": []}
        r = await self.hub.http.get(url + self.path, headers={"Authorization": self.scheme.format(key)})
        if r.status_code in (401, 403):
            return {"state": "auth", "items": []}
        r.raise_for_status()
        items = self.parse(r.json())
        if target != self.target:
            raise RuntimeError("settings changed")
        return {"state": "ok", "items": items}


class QbittorrentProvider(KeyedProvider):
    name = "homelab_qbittorrent"
    interval = 5.0
    path = "/api/v2/torrents/info?filter=downloading"
    scheme = "Bearer {}"
    STATES = ("downloading", "forcedDL", "stalledDL", "metaDL", "forcedMetaDL")

    def parse(self, data: Any) -> list[dict[str, Any]]:
        out = [
            {
                "name": plain(t.get("name") or "?").replace(".", " ").replace("_", " ")[:60],
                "progress": float(t.get("progress") or 0),
                "speed": int(t.get("dlspeed") or 0),
            }
            for t in data
            if t.get("state") in self.STATES
        ]
        return sorted(out, key=lambda d: -d["speed"])


class JellyfinProvider(KeyedProvider):
    name = "homelab_jellyfin"
    interval = 15.0
    path = "/Sessions?activeWithinSeconds=960"
    scheme = 'MediaBrowser Token="{}"'

    def parse(self, data: Any) -> list[dict[str, Any]]:
        out = []
        for x in data:
            item, play = x.get("NowPlayingItem"), x.get("PlayState") or {}
            if not item:
                continue
            total, pos = item.get("RunTimeTicks"), play.get("PositionTicks")
            out.append(
                {
                    "name": plain(item.get("SeriesName") or item.get("Name") or "?")[:60],
                    "user": plain(x.get("UserName") or "?")[:12],
                    "paused": bool(play.get("IsPaused")),
                    "progress": pos / total if pos and total else 0.0,
                }
            )
        return out


def parse_speed(data: Any) -> dict[str, float] | None:
    """Speedtest Tracker's latest result -> {down, up, at} in Mbit/s; None when that test failed."""
    d = data.get("data") or {}
    if d.get("failed") or not d.get("download") or not d.get("upload"):
        return None
    at = datetime.fromisoformat(d["created_at"]).timestamp()
    return {"down": float(d["download"]), "up": float(d["upload"]), "at": at}


def speed_text(mbps: float) -> str:
    """At most 11 pixels wide: 628, then 1.2 (Gbit/s), then 10G."""
    if mbps < 999.5:
        return f"{mbps:.0f}"
    return f"{mbps / 1000:.1f}" if mbps < 9950 else f"{mbps / 1000:.0f}G"


class SpeedProvider(Provider[dict[str, float]]):
    """The last Speedtest Tracker result, from the endpoint it keeps open for dashboards (no API key)."""

    name = "homelab_speed"
    interval = 300.0
    retry = 60.0

    def __init__(self, hub: Any) -> None:
        super().__init__(hub)
        self.url = ""

    def configure(self, url: str) -> None:
        url = url.strip().rstrip("/")
        if url != self.url:
            self.url, self.value, self.updated = url, None, 0.0
            self.refresh()

    async def fetch(self) -> dict[str, float]:
        url = self.url
        if not url:
            return {}
        r = await self.hub.http.get(f"{url}/api/speedtest/latest", headers={"Accept": "application/json"})
        r.raise_for_status()
        found = parse_speed(r.json())
        if url != self.url:
            raise RuntimeError("settings changed")
        return found or self.value or {}  # a failed test keeps the last good one, until it is too old


# DeskDot loads plugins before it builds its providers
for _cls in (KumaProvider, HostProvider, QbittorrentProvider, JellyfinProvider, SpeedProvider):
    if _cls.name not in {c.name for c in providers.ALL}:
        providers.ALL = (*providers.ALL, _cls)


# ------------------------------------------------------------------ screens
class HomelabSettings(AppSettings):
    lang: str = Choice("en", {"en": "English", "pt": "Portugues"}, title="Language")


class KumaSettings(HomelabSettings):
    url: str = Field("", max_length=120, title="Uptime Kuma address", description="e.g. http://kuma.local:3001")
    slug: str = Field("default", max_length=60, title="Status page slug", description="the part after /status/")


class StatusSettings(KumaSettings):
    takeover: bool = Field(True, title="Take over the panel on an outage")


class InternetSettings(KumaSettings):
    monitor: str = Field("Internet", max_length=60, title="Monitor name in Uptime Kuma")
    speed_url: str = Field(
        "", max_length=120, title="Speedtest Tracker address", description="Optional: adds download and upload"
    )


class LimitSettings(HomelabSettings):
    warn: int = Field(80, ge=10, le=100, title="Amber above (%)")
    crit: int = Field(92, ge=10, le=100, title="Red above (%)")
    temp_warn: int = Field(75, ge=30, le=110, title="Temperature: amber above")
    temp_crit: int = Field(88, ge=30, le=110, title="Temperature: red above")


class HostSettings(LimitSettings):
    title: str = Field("", max_length=8, title="Server name", description="Shown on top; empty = bars instead")
    path: str = Field("data/host.json", max_length=80, title="JSON file")


class HostsSettings(LimitSettings):
    title: str = Field("A", max_length=3, title="First server: short name")
    path: str = Field("data/a.json", max_length=80, title="First server: JSON file")
    title2: str = Field("B", max_length=3, title="Second server: short name")
    path2: str = Field("data/b.json", max_length=80, title="Second server: JSON file")


class DisksSettings(HomelabSettings):
    title: str = Field("A", max_length=8, title="First server: name")
    path: str = Field("data/a.json", max_length=80, title="First server: JSON file")
    title2: str = Field("B", max_length=8, title="Second server: name")
    path2: str = Field("", max_length=80, title="Second server: JSON file", description="Empty = only one server")
    takeover: bool = Field(True, title="Take over the panel when a disk is failing")


def lookup(app: App, name: str) -> Any:
    """The provider, or None in a bare preview."""
    try:
        return app.ctx.provider(name)
    except (KeyError, AttributeError):
        return None


class KumaApp(App):
    uses = ("homelab_kuma",)
    fps = 4.0

    def on_start(self) -> None:
        p = lookup(self, "homelab_kuma")
        if p is not None:
            p.want(self.settings.url, self.settings.slug)

    def on_settings(self) -> None:
        self.on_start()

    def monitors(self) -> list[dict[str, Any]] | None:
        """None when there is no data, or it is too old to trust."""
        p, key = lookup(self, "homelab_kuma"), f"{self.settings.url}|{self.settings.slug}"
        if p is None or time.time() - p.fresh.get(key, 0.0) > STALE_AFTER:
            return None
        return (p.value or {}).get(key)

    @property
    def tr(self) -> dict[str, str]:
        return TEXT[self.settings.lang]

    def dots(self, f: Frame, ms: list[dict[str, Any]]) -> None:
        """One dot per service, up to three rows at the bottom."""
        colors = {UP: GREEN, DOWN: RED, PENDING: AMBER, MAINTENANCE: BLUE}
        for r in range(0, min(len(ms), 48), 16):
            row = ms[r : r + 16]
            x0 = (32 - (len(row) * 2 - 1)) // 2
            for i, m in enumerate(row):
                f.set(x0 + i * 2, 27 + r // 8, colors.get(m["status"], GREY))


@register
class HomelabStatus(KumaApp):
    id = "homelab_status"
    name = "Homelab Status"
    description = "Services up / total from Uptime Kuma. Takes over the panel when one goes down."
    icon = "server"
    category = "data"
    Settings = StatusSettings

    def down(self) -> list[dict[str, Any]]:
        return [m for m in self.monitors() or [] if m["status"] == DOWN]

    def watches_focus(self) -> bool:
        self.on_start()  # a playlist slot can be watched before it is ever shown
        return self.settings.takeover

    def wants_focus(self) -> bool:
        return self.settings.takeover and bool(self.down())

    def render(self, f: Frame, t: float) -> None:
        ms, tr = self.monitors(), self.tr
        heading(f, 1, tr["services"], BLUE)
        if not ms:
            f.text_center(14, tr["nodata"] if self.settings.url else tr["setup"], AMBER)
            return
        bad = self.down()
        if bad:
            f.clear()
            self._alert(f, t, bad)
            return
        waiting = any(m["status"] == PENDING for m in ms)
        count = f"{sum(m['status'] == UP for m in ms)}/{len(ms)}"
        f.text_center(9, count, WHITE, font="small" if measure(count, "small") <= 32 else "tiny")
        f.text_center(19, tr["warn"] if waiting else tr["ok"], AMBER if waiting else GREEN)
        self.dots(f, ms)

    def _alert(self, f: Frame, t: float, bad: list[dict[str, Any]]) -> None:
        f.rect(0, 0, 32, 32, RED if int(t * 2) % 2 == 0 else scale(RED, 0.4), fill=False)
        head = self.tr["down"] if len(bad) == 1 else f"{len(bad)} {self.tr['many']}"
        f.text_center(5, head, RED, font="small" if measure(head, "small") <= 28 else "tiny")
        name = bad[int(t // 8) % len(bad)]["name"]
        w = measure(name)
        x = (32 - w) // 2 if w <= 28 else 30 - int((t % 8) * 8) % (w + 30)
        f.text(x, 18, name, WHITE, clip=(2, 14, 29, 28))


@register
class HomelabInternet(KumaApp):
    id = "homelab_internet"
    name = "Homelab Internet"
    description = "Latency of one Uptime Kuma monitor, with its recent history and the last speed test."
    icon = "wifi"
    category = "data"
    Settings = InternetSettings
    uses = ("homelab_kuma", "homelab_speed")

    def on_start(self) -> None:
        super().on_start()
        p = lookup(self, "homelab_speed")
        if p is not None:
            p.configure(self.settings.speed_url)

    def speed(self) -> dict[str, float] | None:
        p = lookup(self, "homelab_speed")
        v = p.value if p is not None and self.settings.speed_url else None
        return v if v and time.time() - v["at"] < SPEED_STALE else None

    @staticmethod
    def speeds(f: Frame, y: int, speed: dict[str, float]) -> None:
        """Download on the left half, upload on the right, each with its triangle."""
        for x0, key, color, base, tip in ((0, "down", BLUE, 1, 3), (17, "up", AMBER, 2, 1)):
            text = speed_text(speed[key])
            x = x0 + (11 - measure(text, "tiny")) // 2
            f.rect(x, y + base, 3, 2, color)
            f.set(x + 1, y + tip, color)
            f.text(x + 4, y, text, WHITE)

    def render(self, f: Frame, t: float) -> None:
        ms, tr = self.monitors(), self.tr
        heading(f, 1, tr["net"], BLUE)
        if ms is None:
            f.text_center(14, tr["nodata"] if self.settings.url else tr["setup"], AMBER)
            return
        m = next((m for m in ms if m["name"] == plain(self.settings.monitor)), None)
        if m is None:
            f.text_center(14, tr["missing"], AMBER)
        elif m["status"] == DOWN:
            f.text_center(14, tr["down"], RED, font="small")
        else:
            f.text_center(9, "--" if m["ping"] is None else f"{m['ping']:.0f}MS", WHITE, font="small")
            speed = self.speed()
            y, h = (18, 6) if speed else (19, 12)
            f.sparkline(1, y, 30, h, m["history"][-30:], GREEN, fill=scale(GREEN, 0.3))
            if speed:
                self.speeds(f, 26, speed)


class HostApp(App):
    uses = ("homelab_hostfile",)
    fps = 1.0

    def paths(self) -> list[str]:
        return [self.settings.path]

    def on_start(self) -> None:
        p = lookup(self, "homelab_hostfile")
        if p is not None:
            for path in self.paths():
                p.want(path)

    def on_settings(self) -> None:
        self.on_start()

    def data(self, path: str) -> dict[str, Any] | None:
        p = lookup(self, "homelab_hostfile")
        d = (p.value or {}).get(path) if p is not None else None
        return d if d and time.time() - d["_at"] <= STALE_AFTER else None

    def rows(self) -> tuple[tuple[str, str], ...]:
        return (("CPU", "cpu"), ("RAM", "ram"), (TEXT[self.settings.lang]["disk"], "disk"), ("TMP", "temp"))

    def color(self, key: str, v: float) -> tuple[int, int, int]:
        s = self.settings
        warn, crit = (s.temp_warn, s.temp_crit) if key == "temp" else (s.warn, s.crit)
        return RED if v >= crit else AMBER if v >= warn else GREEN


@register
class HomelabHost(HostApp):
    id = "homelab_host"
    name = "Homelab Host"
    description = "CPU, RAM, disk and temperature of a server, from a small JSON file."
    icon = "cpu"
    category = "data"
    Settings = HostSettings

    def render(self, f: Frame, t: float) -> None:
        d, title = self.data(self.settings.path), plain(self.settings.title)
        if d is None:
            f.text_center(1, title or "HOST", BLUE)
            f.text_center(14, TEXT[self.settings.lang]["nodata"], AMBER)
            return
        if title:
            f.text_center(0, title, BLUE)
        top, step = (8, 6) if title else (0, 8)
        for i, (label, key) in enumerate(self.rows()):
            y, v = top + i * step, d.get(key)
            f.text(0, y, label, GREY)
            if not isinstance(v, (int, float)):
                f.text_right(31, y, "--", GREY)
                continue
            f.text_right(31, y, f"{v:.0f}", self.color(key, v) if title else WHITE)
            if not title:
                f.bar(0, y + 6, 32, 1, v / 100, self.color(key, v), track=TRACK)


@register
class HomelabHosts(HostApp):
    id = "homelab_hosts"
    name = "Homelab Two Hosts"
    description = "CPU, RAM, disk and temperature of two servers side by side."
    icon = "server-cog"
    category = "data"
    Settings = HostsSettings

    def paths(self) -> list[str]:
        return [self.settings.path, self.settings.path2]

    def render(self, f: Frame, t: float) -> None:
        for i, (label, _) in enumerate(self.rows()):
            f.text(0, 8 + i * 6, label[0], GREY)
        s = self.settings
        for right, title, path in ((18, s.title, s.path), (31, s.title2, s.path2)):
            d = self.data(path)
            f.text_right(right, 0, plain(title), BLUE if d else AMBER)
            for i, (_, key) in enumerate(self.rows()):
                v = (d or {}).get(key)
                known = isinstance(v, (int, float))
                text, color = (f"{v:.0f}", self.color(key, v)) if known else ("--", GREY if d else AMBER)
                f.text_right(right, 8 + i * 6, text, color)


@register
class HomelabDisks(HostApp):
    id = "homelab_disks"
    name = "Homelab Disks"
    description = "Health of every disk in %, by server. Takes over the panel when one is failing."
    icon = "hard-drive"
    category = "data"
    Settings = DisksSettings
    seconds = 5  # per page, when they do not fit together

    def hosts(self) -> list[tuple[str, str]]:
        s = self.settings
        return [(plain(t), p) for t, p in ((s.title, s.path), (s.title2, s.path2)) if p]

    def paths(self) -> list[str]:
        return [p for _, p in self.hosts()]

    def disks(self, path: str) -> list[dict[str, Any]] | None:
        found = (self.data(path) or {}).get("disks")
        return sorted(found, key=lambda d: d["type"]) if isinstance(found, list) else None

    def watches_focus(self) -> bool:
        self.on_start()
        return self.settings.takeover

    def wants_focus(self) -> bool:
        return self.settings.takeover and any(disk_color(d) == RED for p in self.paths() for d in self.disks(p) or [])

    def pages(self) -> list[list[tuple[str, list[tuple[str, dict[str, Any]]] | None]]]:
        """[[(server, [(label, disk)])]]: everything on one page when it fits, else four disks per page."""
        blocks = []
        for title, path in self.hosts():
            disks = self.disks(path)
            rows = None
            if disks is not None:
                kinds = [d["type"] for d in disks]
                rows = [
                    (k if kinds.count(k) == 1 else f"{k}{kinds[: i + 1].count(k)}", d)
                    for i, (k, d) in enumerate(zip(kinds, disks, strict=True))
                ]
            blocks.append((title, rows))
        if sum(1 + max(1, len(rows or ())) for _, rows in blocks) <= 5:
            return [blocks]
        return [[(t, rows and rows[i : i + 4])] for t, rows in blocks for i in range(0, max(1, len(rows or ())), 4)]

    def render(self, f: Frame, t: float) -> None:
        pages, y = self.pages(), 0
        for title, rows in pages[int(t // self.seconds) % len(pages)] if pages else []:
            heading(f, y, title, BLUE)
            y += 7
            if not rows:
                f.text_center(y, TEXT[self.settings.lang]["nodata"], AMBER)
                y += 7
                continue
            for label, d in rows:
                self._row(f, y, label, d)
                y += 6
            y += 1

    def _row(self, f: Frame, y: int, label: str, d: dict[str, Any]) -> None:
        tr, health, color = TEXT[self.settings.lang], disk_health(d), disk_color(d)
        text = "--" if health is None else f"{health}%"
        if d.get("ok") is False:
            text = tr["gone"] if d.get("gone") else tr["failed"]
        elif measure(label, "tiny") + measure(text, "tiny") > 25:
            text = text.rstrip("%")
        f.text(0, y, label, GREY)
        f.text_right(26, y, text, WHITE if color == GREEN else color)
        f.rect(29, y + 1, 3, 3, color)


@register
class HomelabClock(KumaApp):
    id = "homelab_clock"
    name = "Homelab Clock"
    description = "Date, time, temperature outside and one dot per Uptime Kuma service."
    icon = "clock"
    category = "time"
    uses = ("homelab_kuma", "weather")
    fps = 2.0
    Settings = KumaSettings

    def render(self, f: Frame, t: float) -> None:
        now = time.localtime()
        f.text_center(1, f"{DAYS[self.settings.lang][now.tm_wday]} {now.tm_mday}", GREY)
        clock = f"{now.tm_hour:02d}:{now.tm_min:02d}"
        f.text_center(9, clock, WHITE, font="small")
        w = lookup(self, "weather")
        if w is not None and w.value and w.age < 3 * 3600:
            temp, unit = w.value["temp"], w.value["unit"]
            f.text_center(19, f"{temp}°{unit}", temp_color(temp, unit))
        ms = self.monitors()
        if ms:
            self.dots(f, ms)
        elif self.settings.url:
            f.hline(8, 28, 16, AMBER)  # no news from Uptime Kuma


class AnomalySettings(HostsSettings):
    url: str = Field("", max_length=120, title="Uptime Kuma address", description="Empty = do not watch latency")
    slug: str = Field("default", max_length=60, title="Status page slug", description="the part after /status/")
    monitor: str = Field("Internet", max_length=60, title="Monitor name in Uptime Kuma")


@register
class HomelabAnomaly(KumaApp, HostApp):
    id = "homelab_anomaly"
    name = "Homelab Anomaly"
    description = "High or unusual load, heat or latency. Skipped in the playlist while all is normal."
    icon = "triangle-alert"
    category = "data"
    uses = ("homelab_kuma", "homelab_hostfile")
    fps = 2.0
    Settings = AnomalySettings
    seconds = 6  # per item

    def on_start(self) -> None:
        KumaApp.on_start(self)
        HostApp.on_start(self)

    def paths(self) -> list[str]:
        return [self.settings.path, self.settings.path2]

    def found(self) -> list[dict[str, Any]]:
        now, cache = time.time(), getattr(self, "_cache", None)
        if cache is None or not 0 <= now - cache[0] < 2:
            cache = self._cache = (now, self._find(now))
        return cache[1]

    def _find(self, now: float) -> list[dict[str, Any]]:
        s, out = self.settings, []
        p = lookup(self, "homelab_hostfile")
        for title, path in ((s.title, s.path), (s.title2, s.path2)):
            past = list(p.history.get(path, ())) if p is not None else []
            out += [{**a, "host": plain(title)} for a in host_anomalies(past, now, s)]
        m = next((m for m in self.monitors() or [] if m["name"] == plain(s.monitor)), None)
        if m is not None and m["status"] == UP:  # an outage belongs to Homelab Status
            slow = ping_anomaly(m["history"])
            if slow:
                out.append(slow)
        return sorted(out, key=lambda a: not a["red"])

    def on_settings(self) -> None:
        self._cache = None
        self.on_start()

    def watches_focus(self) -> bool:
        self.on_start()
        return True  # keeps the history growing while other screens are shown

    def relevant(self) -> bool:
        return bool(self.found())

    def wants_focus(self) -> bool:
        return any(a["red"] for a in self.found())

    def render(self, f: Frame, t: float) -> None:
        found, tr = self.found(), self.tr
        if not found:
            f.text_center(1, tr["warn"], BLUE)
            f.text_center(14, tr["ok"], GREEN)
            return
        reds = [a for a in found if a["red"]]
        shown = reds or found  # while it holds the panel, only what is critical
        a = shown[int(t // self.seconds) % len(shown)]
        color, v = RED if a["red"] else AMBER, a["value"]
        f.text_center(1, tr["warn"], color)
        if a["key"] == "ping":
            name, text, full = tr["net"], f"{v:.0f}MS", max(200.0, v)
        else:
            label = {"disk": tr["disk"], "temp": "TEMP"}.get(a["key"], a["key"].upper())
            name, full = f"{a['host']} {label}", 100.0
            text = f"{v:.0f}" + ("°C" if a["key"] == "temp" else "%")
        heading(f, 9, name, WHITE)
        f.text_center(16, text, color, font="small" if measure(text, "small") <= 32 else "tiny")
        f.bar(1, 26, 30, 2, v / full, color, track=TRACK)
        if a["normal"] is not None:  # where it usually is
            f.vline(1 + round(29 * min(1.0, a["normal"] / full)), 29, 2, GREY)


class TranslatedWeatherSettings(WeatherSettings):
    lang: str = Choice("en", {"en": "English", "pt": "Portugues"}, title="Language")


@register
class HomelabWeather(Weather):
    id = "homelab_weather"
    name = "Homelab Weather"
    description = "DeskDot's animated weather, with the condition in your language."
    Settings = TranslatedWeatherSettings

    def _data(self) -> tuple[Any, dict[str, Any] | None]:
        p, d = super()._data()
        if d and self.settings.lang == "pt":
            d = {**d, "label": CONDITIONS_PT.get(d["label"], d["label"])}
        return p, d


def short_speed(bps: float) -> str:
    for unit, k in (("G", 1e9), ("M", 1e6), ("K", 1e3)):
        if bps >= k:
            v = bps / k
            return f"{v:.0f}{unit}B/S" if v >= 10 else f"{v:.1f}{unit}B/S"
    return "0KB/S"


def secret(title: str, description: str) -> Any:
    extra = {"format": "password", "writeOnly": True}
    return Field("", max_length=80, title=title, description=description, json_schema_extra=extra)


class DownloadsSettings(HomelabSettings):
    url: str = Field("", max_length=80, title="qBittorrent address", description="e.g. http://qbit.local:8080")
    key: str = secret("API key", "qBittorrent 5.2 or newer: Options > Web UI > API key")


class WatchingSettings(HomelabSettings):
    url: str = Field("", max_length=80, title="Jellyfin address", description="e.g. http://jellyfin.local:8096")
    key: str = secret("API key", "Jellyfin: Dashboard > API Keys")


class KeyedApp(App):
    """Shows one item at a time; the playlist skips it while there is nothing to show."""

    source = ""
    heading = ""
    fps = 8.0
    seconds = 8  # per item

    def on_start(self) -> None:
        p = lookup(self, self.source)
        if p is not None:
            p.configure(self.settings.url, self.settings.key)

    def on_settings(self) -> None:
        self.on_start()

    def _value(self) -> dict[str, Any] | None:
        p = lookup(self, self.source)
        return p.value if p is not None and p.age <= STALE_AFTER else None

    def watches_focus(self) -> bool:
        self.on_start()
        return True  # keeps the data fresh, so relevant() is right when the playlist gets here

    def relevant(self) -> bool:
        return bool((self._value() or {}).get("items"))

    def render(self, f: Frame, t: float) -> None:
        tr, v = TEXT[self.settings.lang], self._value()
        heading(f, 1, tr[self.heading], BLUE)
        if v is None or v["state"] != "ok":
            state = v["state"] if v else "nodata"
            f.text_center(14, tr[{"unset": "key", "auth": "badkey"}.get(state, "nodata")], AMBER)
        elif not v["items"]:
            f.text_center(14, tr["idle"], GREY)
        else:
            items = v["items"]
            self.item(f, t % self.seconds, items[int(t // self.seconds) % len(items)], items)

    def item(self, f: Frame, t: float, it: dict[str, Any], items: list[dict[str, Any]]) -> None:
        raise NotImplementedError


@register
class HomelabDownloads(KeyedApp):
    id = "homelab_downloads"
    name = "Homelab Downloads"
    description = "What qBittorrent is downloading: name, total speed and progress."
    icon = "download"
    category = "data"
    uses = ("homelab_qbittorrent",)
    source = "homelab_qbittorrent"
    heading = "downloads"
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
    heading = "watching"
    Settings = WatchingSettings

    def item(self, f: Frame, t: float, it: dict[str, Any], items: list[dict[str, Any]]) -> None:
        color = AMBER if it["paused"] else GREEN
        draw_marquee(f, it["name"], t, 1, 9, 30, WHITE, speed=8.0)
        draw_marquee(f, it["user"], t, 1, 17, 30, color, speed=8.0)
        f.bar(1, 26, 30, 3, it["progress"], color, track=TRACK)
