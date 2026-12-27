"""Homelab screens for DeskDot (iDotMatrix 32x32).

Three apps:
  homelab_status    services up / total from an Uptime Kuma public status page; takes over the panel on an outage
  homelab_internet  latency of one Kuma monitor, with a sparkline
  homelab_host      CPU / RAM / disk / temperature of a server, read from a small JSON file

No password or API key is needed. Copy this file to DeskDot's `plugins/` folder and restart it.
"""

from __future__ import annotations

import asyncio
import json
import time
import unicodedata
from pathlib import Path
from typing import Any
from urllib.parse import quote

from pydantic import Field

from deskdot import providers
from deskdot.engine import App, AppSettings, Choice, register
from deskdot.gfx import Frame, scale
from deskdot.gfx.font import measure
from deskdot.providers.base import Provider

GREEN, RED, AMBER, BLUE = (0, 220, 90), (255, 30, 30), (255, 150, 0), (40, 150, 255)
WHITE, GREY, TRACK = (255, 255, 255), (130, 130, 150), (50, 50, 66)
DOWN, UP, PENDING, MAINTENANCE = 0, 1, 2, 3
STALE_AFTER = 120.0  # seconds without fresh data before a screen says so

TEXT = {
    "en": {
        "services": "SERVER", "ok": "ALL OK", "down": "DOWN", "many": "DOWN", "net": "INTERNET",
        "nodata": "NO DATA", "setup": "SET URL", "disk": "DSK", "warn": "CHECK", "missing": "NOT FND",
    },
    "pt": {
        "services": "SERVIDOR", "ok": "TUDO OK", "down": "CAIU", "many": "FORA", "net": "INTERNET",
        "nodata": "S/ DADO", "setup": "POR URL", "disk": "HD", "warn": "ATENCAO", "missing": "NAO TEM",
    },
}  # fmt: skip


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
                    "history": [b["ping"] for b in hb[-40:] if b.get("ping") is not None],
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
        return out


for _cls in (KumaProvider, HostProvider):  # DeskDot loads plugins before it builds its providers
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


class HostSettings(HomelabSettings):
    title: str = Field("", max_length=8, title="Server name", description="Shown on top; empty = bars instead")
    path: str = Field("data/host.json", max_length=80, title="JSON file")
    warn: int = Field(80, ge=10, le=100, title="Amber above (%)")
    crit: int = Field(92, ge=10, le=100, title="Red above (%)")
    temp_warn: int = Field(75, ge=30, le=110, title="Temperature: amber above")
    temp_crit: int = Field(88, ge=30, le=110, title="Temperature: red above")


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
        f.text_center(1, tr["services"], BLUE)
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
        self._dots(f, ms)

    def _dots(self, f: Frame, ms: list[dict[str, Any]]) -> None:
        colors = {UP: GREEN, PENDING: AMBER, MAINTENANCE: BLUE}
        for r in range(0, min(len(ms), 48), 16):
            row = ms[r : r + 16]
            x0 = (32 - (len(row) * 2 - 1)) // 2
            for i, m in enumerate(row):
                f.set(x0 + i * 2, 27 + r // 8, colors.get(m["status"], GREY))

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
    description = "Latency of one Uptime Kuma monitor, with its recent history."
    icon = "wifi"
    category = "data"
    Settings = InternetSettings

    def render(self, f: Frame, t: float) -> None:
        ms, tr = self.monitors(), self.tr
        f.text_center(1, tr["net"], BLUE)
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
            f.sparkline(1, 19, 30, 12, m["history"][-30:], GREEN, fill=scale(GREEN, 0.3))


@register
class HomelabHost(App):
    id = "homelab_host"
    name = "Homelab Host"
    description = "CPU, RAM, disk and temperature of a server, from a small JSON file."
    icon = "cpu"
    category = "data"
    uses = ("homelab_hostfile",)
    fps = 1.0
    Settings = HostSettings

    def on_start(self) -> None:
        p = lookup(self, "homelab_hostfile")
        if p is not None:
            p.want(self.settings.path)

    def on_settings(self) -> None:
        self.on_start()

    def _data(self) -> dict[str, Any] | None:
        p = lookup(self, "homelab_hostfile")
        d = (p.value or {}).get(self.settings.path) if p is not None else None
        return d if d and time.time() - d["_at"] <= STALE_AFTER else None

    def render(self, f: Frame, t: float) -> None:
        s, d, tr = self.settings, self._data(), TEXT[self.settings.lang]
        if d is None:
            f.text_center(1, plain(s.title) or "HOST", BLUE)
            f.text_center(14, tr["nodata"], AMBER)
            return
        rows = (
            ("CPU", d.get("cpu"), s.warn, s.crit),
            ("RAM", d.get("ram"), s.warn, s.crit),
            (tr["disk"], d.get("disk"), s.warn, s.crit),
            ("TMP", d.get("temp"), s.temp_warn, s.temp_crit),
        )
        title = plain(s.title)
        if title:
            f.text_center(0, title, BLUE)
        top, step = (8, 6) if title else (0, 8)
        for i, (label, v, warn, crit) in enumerate(rows):
            y = top + i * step
            f.text(0, y, label, GREY)
            if not isinstance(v, (int, float)):
                f.text_right(31, y, "--", GREY)
                continue
            color = RED if v >= crit else AMBER if v >= warn else GREEN
            f.text_right(31, y, f"{v:.0f}", color if title else WHITE)
            if not title:
                f.bar(0, y + 6, 32, 1, v / 100, color, track=TRACK)
