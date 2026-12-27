"""Every screen in every state, against made-up servers. See scenes.py."""

import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image

from deskdot.engine.app import REGISTRY
from scenes import (
    ALL_UP,
    CALM,
    COLUMNS,
    DISKS,
    DOWN,
    FAST,
    JELLY,
    KUMA,
    MOVIE,
    QBIT,
    SCENES,
    SHEET,
    SLOW,
    TORRENTS,
    TWO,
    UP,
    WORSE_DISKS,
    Screen,
    draw,
    failing,
    jellyfin,
    kuma,
    lately,
    picture,
    qbittorrent,
    sheet,
)  # fmt: skip


class Pictures(unittest.TestCase):
    def test_same_as_the_sheet(self):
        cells = sheet()
        blank = picture([np.zeros((32, 32, 3), np.uint8)] * len(cells), COLUMNS, 1, 0)
        saved = Image.open(SHEET).convert("RGB")
        zoom, gap = 4, 4
        self.assertEqual(saved.size, tuple(n * (32 * zoom + gap) // 32 for n in blank.size), "run tests/scenes.py")
        px = np.asarray(saved)[gap // 2 :: zoom, gap // 2 :: zoom]
        for i, (name, lang) in enumerate(cells):
            y, x = i // COLUMNS * 33, i % COLUMNS * 33
            with self.subTest(name, lang=lang):
                self.assertTrue(np.array_equal(draw(name, lang), px[y : y + 32, x : x + 32]), "looks different")

    def test_every_screen_has_scenes(self):
        ours = {i for i in REGISTRY if i.startswith("homelab_")}
        self.assertEqual({app for _, app, _ in SCENES.values()}, ours)
        self.assertEqual(len(ours), 10)


class Playlist(unittest.TestCase):
    """When a screen is skipped, and when it takes over the panel."""

    def check(self, app, relevant=True, focus=False, **setup):
        s = Screen(app, **setup)
        self.assertEqual((s.ask("relevant"), s.ask("wants_focus")), (relevant, focus))
        return s

    def test_status(self):
        outage = kuma(("A", UP), ("B", DOWN))
        self.check("homelab_status", web=ALL_UP, **KUMA)
        self.check("homelab_status", web=outage, focus=True, **KUMA)
        self.check("homelab_status", web=outage, takeover=False, **KUMA)
        self.check("homelab_status", web=outage, silent=121, **KUMA)
        self.check("homelab_status", web=failing(outage, 500), **KUMA)

    def test_disks(self):
        self.check("homelab_disks", files=DISKS, **TWO)
        self.check("homelab_disks", files=WORSE_DISKS, focus=True, **TWO)
        self.check("homelab_disks", files=WORSE_DISKS, takeover=False, **TWO)
        self.check("homelab_disks", files=WORSE_DISKS, silent=121, **TWO)

    def test_anomaly(self):
        hot, setup = {**CALM, "b": lately(temp=91)}, {**KUMA, **TWO}
        self.check("homelab_anomaly", web=FAST, files=CALM, relevant=False, **setup)
        self.check("homelab_anomaly", web=SLOW, files=CALM, **setup)
        self.check("homelab_anomaly", web=FAST, files=hot, focus=True, **setup)
        self.check("homelab_anomaly", web=FAST, files=hot, silent=121, relevant=False, **setup)
        # an outage belongs to Homelab Status
        self.check("homelab_anomaly", web=kuma(("Internet", DOWN, [14] * 40 + [900] * 3)), relevant=False, **setup)

    def test_downloads_and_watching(self):
        for app, web, idle, setup in (
            ("homelab_downloads", TORRENTS, qbittorrent(), QBIT),
            ("homelab_watching", MOVIE, jellyfin(), JELLY),
        ):
            self.check(app, web=web, **setup)
            self.check(app, web=idle, relevant=False, **setup)
            self.check(app, web=web, silent=121, relevant=False, **setup)
            for error in (401, 500):
                self.check(app, web=failing(web, error), relevant=False, **setup)

    def test_data_keeps_coming_while_another_screen_is_shown(self):
        watching = {i for i in REGISTRY if i.startswith("homelab_") and Screen(i).ask("watches_focus")}
        self.assertEqual(watching, {f"homelab_{i}" for i in ("status", "disks", "anomaly", "downloads", "watching")})
        for app in ("homelab_status", "homelab_disks"):
            self.assertFalse(Screen(app, takeover=False).ask("watches_focus"))


class Settings(unittest.TestCase):
    def test_new_address_drops_the_old_data(self):
        for app, web, setup in (("homelab_downloads", TORRENTS, QBIT), ("homelab_watching", MOVIE, JELLY)):
            s = Screen(app, web=web, **setup)
            provider = s.providers[s.app.uses[0]]
            s.ask("on_settings")
            self.assertTrue(provider.value["items"], "same settings: nothing to drop")
            s.app.settings.url = "http://other"
            s.ask("on_settings")
            self.assertIsNone(provider.value)

    def test_the_key_only_travels_in_the_header(self):
        for app, setup, header in (
            ("homelab_downloads", QBIT, "Bearer secret"),
            ("homelab_watching", JELLY, 'MediaBrowser Token="secret"'),
        ):
            sent = []

            async def get(url, headers, sent=sent):
                sent.append((url, headers))
                raise TimeoutError

            with patch.object(Screen, "_get", staticmethod(get)), self.assertRaises(TimeoutError):
                Screen(app, **{**setup, "key": "secret"})
            [(url, headers)] = sent
            self.assertNotIn("secret", url)
            self.assertEqual(headers, {"Authorization": header})

    def test_bare_preview(self):
        """DeskDot draws its library without our providers."""
        for name in (i for i in REGISTRY if i.startswith("homelab_")):
            s = Screen(name)
            s.providers.clear()
            s.app.on_start()
            s.draw()


if __name__ == "__main__":
    unittest.main()
