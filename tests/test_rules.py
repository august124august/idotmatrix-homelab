"""Anomaly rules, checked against made-up histories. Run with DeskDot's Python: python -m unittest discover tests"""

import asyncio
import importlib.util
import sys
import types
import unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location("homelab", Path(__file__).parents[1] / "plugins" / "homelab.py")
homelab = importlib.util.module_from_spec(spec)
sys.modules["homelab"] = homelab
spec.loader.exec_module(homelab)

NOW = 1_000_000.0
LIMITS = types.SimpleNamespace(warn=80, crit=92, temp_warn=75, temp_crit=88)
CALM = {"cpu": 5, "ram": 30, "disk": 10, "temp": 40}


def history(minutes, last=0, change=None, **base):
    """One reading every 30 s; `change` applies to the `last` readings."""
    n = minutes * 2
    out = [{**CALM, **base, "_at": NOW - 30 * (n - 1 - i)} for i in range(n)]
    for d in out[n - last :]:
        d.update(change or {})
    return out


class HostRules(unittest.TestCase):
    def check(self, past, *expected, now=NOW):
        found = homelab.host_anomalies(past, now, LIMITS)
        self.assertEqual([(a["key"], a["red"]) for a in found], list(expected))

    def test_calm(self):
        self.check(history(70))
        self.check([])

    def test_short_peak_is_ignored(self):
        self.check(history(70, 2, {"cpu": 100}))
        self.check(history(70, 6, {"cpu": 95}))

    def test_high_for_three_minutes(self):
        self.check(history(70, 8, {"cpu": 95}), ("cpu", False))

    def test_a_dip_restarts_the_count(self):
        past = history(70, 8, {"cpu": 95})
        past[-4]["cpu"] = 20
        self.check(past)

    def test_unusual_needs_history(self):
        self.check(history(70, 8, {"cpu": 50}), ("cpu", False))
        self.check(history(10, 8, {"cpu": 50}))
        self.check(history(70, cpu=50))

    def test_critical_is_red_and_first(self):
        self.check(
            history(70, 8, {"cpu": 95, "temp": 90, "disk": 93}), ("temp", True), ("disk", True), ("cpu", False)
        )

    def test_disk_does_not_wait(self):
        self.check(history(1, disk=85), ("disk", False))

    def test_missing_sensor_and_old_data(self):
        self.check(history(70, temp=None))
        self.check(history(70, cpu=99), now=NOW + 200)


class PingRules(unittest.TestCase):
    def test_slow(self):
        self.assertEqual(homelab.ping_anomaly([14] * 57 + [180] * 3)["value"], 180)

    def test_not_slow_enough(self):
        for h in ([14] * 60, [14] * 58 + [180] * 2, [14] * 57 + [40] * 3, [1] * 57 + [30] * 3, [180] * 3):
            self.assertIsNone(homelab.ping_anomaly(h))


class SpeedRules(unittest.TestCase):
    GOOD = {"download": 627.97, "upload": 434.1, "failed": False, "created_at": "2026-01-01T12:00:01.000000-03:00"}

    def fetch(self, body, before=None):
        """One fetch against a fake server; returns the provider's new value."""
        seen = []

        async def get(url, headers):
            seen.append(url)
            return types.SimpleNamespace(raise_for_status=lambda: None, json=lambda: body)

        p = homelab.SpeedProvider(types.SimpleNamespace(http=types.SimpleNamespace(get=get)))
        p.configure("http://speedtest.local/ ")
        p.value = before
        value = asyncio.run(p.fetch())
        self.assertEqual(seen, ["http://speedtest.local/api/speedtest/latest"])
        return value

    def test_good(self):
        self.assertEqual(self.fetch({"data": self.GOOD}), {"down": 627.97, "up": 434.1, "at": 1767279601.0})

    def test_failed_keeps_the_last_good_one(self):
        old = {"down": 1.0, "up": 1.0, "at": 0.0}
        for bad in ({**self.GOOD, "failed": True}, {**self.GOOD, "download": None}, None):
            self.assertEqual(self.fetch({"data": bad}, old), old)
            self.assertEqual(self.fetch({"data": bad}), {})

    def test_text_fits(self):
        for mbps, text in ((0.4, "0"), (627.97, "628"), (999.6, "1.0"), (1234, "1.2"), (9960, "10G"), (25000, "25G")):
            self.assertEqual(homelab.speed_text(mbps), text)
            self.assertLessEqual(homelab.measure(text, "tiny"), 11, text)


class Texts(unittest.TestCase):
    def test_every_text_fits_the_panel(self):
        texts = [t for lang in homelab.TEXT.values() for t in lang.values()] + list(homelab.CONDITIONS_PT.values())
        for text in texts:
            self.assertLessEqual(homelab.heading_width(text), 32, text)
        for text in homelab.CONDITIONS_PT.values():  # drawn by DeskDot, without the narrow I
            self.assertLessEqual(homelab.measure(text, "tiny"), 32, text)


if __name__ == "__main__":
    unittest.main()
