"""update_app(theme_settings=...) on responsive (Anvil) apps: the WDS theme keys of ThemeSetting."""

import asyncio
import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from appsmith_mcp import server  # noqa: E402
from tests.snippet_harness import FakeClient, root_widget  # noqa: E402


def _seed(positioning="ANVIL", theme=None):
    detail = {}
    if positioning:
        detail["appPositioning"] = {"type": positioning}
    if theme is not None:
        detail["themeSetting"] = theme
    app = {"id": "a1", "name": "zz-app", "slug": "zz-app", "applicationDetail": detail}
    return {"widgets": {"0": root_widget()}, "ui": {"applications": {"currentApplication": app}}}


def _updates(client):
    return [a for c in client.calls for a in c["dispatched"] if a["type"] == "UPDATE_APPLICATION"]


class AnvilThemeTests(unittest.TestCase):
    def setUp(self):
        self._client = server.client
        for name, value in (("ensure_ready", AsyncMock()), ("LAYOUT_LOAD_WAIT_MS", 400)):
            patcher = patch.object(server, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def tearDown(self):
        server.client = self._client

    def _update(self, seed, **kwargs):
        server.client = FakeClient(seed)
        return server.client, asyncio.run(server.update_app(**kwargs))

    def test_anvil_theme_valid_keys_dispatched(self):
        client, out = self._update(_seed(), theme_settings={
            "accentColor": "#d54137", "colorMode": "dark", "borderRadius": "0px", "density": 1.2,
            "sizing": 0.8, "fontFamily": "Inter", "appMaxWidth": "MEDIUM"})
        [action] = _updates(client)
        payload = action["payload"]
        # As the editor's theme pane does: the whole theme, and the open app updated in place.
        self.assertTrue(payload["currentApp"])
        self.assertEqual(payload["applicationDetail"]["themeSetting"], {
            "accentColor": "#d54137", "colorMode": "DARK", "borderRadius": "0px", "density": 1.2,
            "sizing": 0.8, "fontFamily": "Inter", "appMaxWidth": "MEDIUM"})
        self.assertNotIn("warnings", out)

    def test_anvil_theme_merges_the_current_theme(self):
        # Only the given keys change: the rest comes from the app's theme, then the defaults.
        client, _ = self._update(_seed(theme={"borderRadius": "20px", "accentColor": "#0080ff"}),
                                 theme_settings={"accentColor": "#02925c"})
        [action] = _updates(client)
        self.assertEqual(action["payload"]["applicationDetail"]["themeSetting"], {
            "fontFamily": "System Default", "accentColor": "#02925c", "colorMode": "LIGHT",
            "borderRadius": "20px", "density": 1, "sizing": 1, "appMaxWidth": "LARGE"})

    def test_anvil_theme_numeric_border_radius_becomes_px(self):
        client, _ = self._update(_seed(), theme_settings={"borderRadius": 8})
        [action] = _updates(client)
        self.assertEqual(action["payload"]["applicationDetail"]["themeSetting"]["borderRadius"], "8px")

    def test_anvil_theme_bad_color_mode_refused(self):
        bad = ({"colorMode": "SEPIA"}, {"appMaxWidth": "HUGE"}, {"accentColor": "not a color!"},
               {"density": "big"}, {"sizing": 0}, {"density": True}, {"borderRadius": "round"},
               {"fontFamily": ""})
        for theme in bad:
            with self.subTest(theme=theme):
                server.client = FakeClient(_seed())
                with self.assertRaises(ValueError) as ctx:
                    asyncio.run(server.update_app(theme_settings=theme))
                self.assertIn(next(iter(theme)), str(ctx.exception))
                self.assertEqual(_updates(server.client), [])

    def test_anvil_theme_unknown_key_warns(self):
        client, out = self._update(_seed(), theme_settings={"accentColor": "#6b35ff", "primaryColor": "#000"})
        [action] = _updates(client)
        self.assertNotIn("primaryColor", action["payload"]["applicationDetail"]["themeSetting"])
        [warning] = out["warnings"]
        self.assertIn("primaryColor", warning)
        for key in ("accentColor", "colorMode", "borderRadius", "density", "sizing", "fontFamily", "appMaxWidth"):
            self.assertIn(key, warning)

    def test_anvil_theme_only_unknown_keys_refused(self):
        server.client = FakeClient(_seed())
        with self.assertRaises(ValueError) as ctx:
            asyncio.run(server.update_app(theme_settings={"primaryColor": "#000"}))
        self.assertIn("accentColor", str(ctx.exception))
        self.assertEqual(_updates(server.client), [])

    def test_instance_theme_switches_to_custom(self):
        # Business edition: under themeSource INSTANCE the app's own theme keys are ignored
        # (seen live: accentColor saved, buttons kept the instance blue). Like the pane's
        # "customize" switch, a visual change moves the app to CUSTOM, with a warning.
        client, out = self._update(_seed(theme={"themeSource": "INSTANCE", "accentColor": "#0080ff"}),
                                   theme_settings={"accentColor": "#d54137"})
        [action] = _updates(client)
        theme = action["payload"]["applicationDetail"]["themeSetting"]
        self.assertEqual(theme["themeSource"], "CUSTOM")
        self.assertEqual(theme["accentColor"], "#d54137")
        self.assertTrue(any("INSTANCE" in w and "CUSTOM" in w for w in out["warnings"]), out)

    def test_explicit_theme_source_is_kept(self):
        client, out = self._update(_seed(theme={"themeSource": "CUSTOM"}),
                                   theme_settings={"themeSource": "instance", "appBackground": "#fafafa"})
        [action] = _updates(client)
        theme = action["payload"]["applicationDetail"]["themeSetting"]
        self.assertEqual(theme["themeSource"], "INSTANCE")
        self.assertEqual(theme["appBackground"], "#fafafa")
        self.assertNotIn("warnings", out)

    def test_bad_theme_source_refused(self):
        server.client = FakeClient(_seed())
        with self.assertRaises(ValueError) as ctx:
            asyncio.run(server.update_app(theme_settings={"themeSource": "BRAND"}))
        self.assertIn("themeSource", str(ctx.exception))

    def test_fixed_theme_unchanged(self):
        client, out = self._update(_seed(positioning=None), theme_settings={"sizing": 1.0, "anything": 1})
        [action] = _updates(client)
        self.assertEqual(action["payload"]["applicationDetail"]["themeSetting"], {"sizing": 1.0, "anything": 1})
        self.assertNotIn("currentApp", action["payload"])
        self.assertNotIn("warnings", out)


if __name__ == "__main__":
    unittest.main()
