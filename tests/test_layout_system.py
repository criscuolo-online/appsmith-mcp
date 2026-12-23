"""The editor reports which layout system the app uses (FIXED / AUTO / ANVIL)."""

import asyncio
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from appsmith_mcp import server  # noqa: E402
from tests.snippet_harness import FakeClient, root_widget  # noqa: E402


def _seed(positioning=None):
    app = {"id": "a1", "name": "App"}
    if positioning is not None:
        app["applicationDetail"] = {"appPositioning": {"type": positioning}}
    return {"widgets": {"0": root_widget()}, "ui": {"applications": {"currentApplication": app}}}


class LayoutSystemTests(unittest.TestCase):
    def setUp(self):
        self._client = server.client
        patcher = patch.object(server, "ensure_ready", new=AsyncMock())
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        server.client = self._client

    def _context(self, seed):
        server.client = FakeClient(seed)
        return asyncio.run(server.get_build_context())

    def test_layout_system_reports_anvil(self):
        self.assertEqual(self._context(_seed("ANVIL"))["layoutSystem"], "ANVIL")

    def test_layout_system_defaults_to_fixed(self):
        self.assertEqual(self._context(_seed())["layoutSystem"], "FIXED")

    def test_layout_system_auto(self):
        self.assertEqual(self._context(_seed("AUTO"))["layoutSystem"], "AUTO")

    def test_state_summary_and_helper(self):
        server.client = FakeClient(_seed("ANVIL"))
        self.assertEqual(asyncio.run(server.get_state_summary())["layoutSystem"], "ANVIL")
        self.assertEqual(asyncio.run(server._layout_system()), "ANVIL")

    def test_layout_system_waits_for_the_editor_to_load(self):
        # Right after create_app the editor re-initialises: until the app is loaded there is no
        # current application, which must not read as FIXED.
        server.client = FakeClient({**_seed("ANVIL"), "appLoadsAfterMs": 400})
        self.assertEqual(asyncio.run(server._layout_system()), "ANVIL")


PAGE = "aaaaaaaaaaaaaaaaaaaaaaaa"
OTHER_PAGE = "cccccccccccccccccccccccc"


def _app(app_id, slug=None, positioning=None, **extra):
    app = {"id": app_id, "name": app_id, **extra}
    if slug is not None:
        app["slug"] = slug
    if positioning is not None:
        app["applicationDetail"] = {"appPositioning": {"type": positioning}}
    return app


def _on(url, app, pages=(PAGE,), list_app=None, **extra):
    """The editor on `url`, its store holding `app` and a page list (as Appsmith keeps it:
    `pageList.applicationId` + pages with `pageId`/`basePageId`) of app `list_app` (default:
    `app` itself)."""
    owner = list_app or (app or {}).get("id") or ""
    page_list = {"currentPageId": pages[0] if pages else "", "applicationId": owner,
                 "pages": [{"pageId": pid, "basePageId": pid, "pageName": f"Page{i + 1}"}
                           for i, pid in enumerate(pages)]}
    return {"widgets": {"0": root_widget()}, "url": url, "pageList": page_list,
            "ui": {"applications": {"currentApplication": app}}, **extra}


class EditorAppMatchTests(unittest.TestCase):
    """R11: on an app editor URL the layout system is only read from the app that URL names."""

    def setUp(self):
        self._client = server.client
        for target, value in ((server, "ensure_ready"), (server, "LAYOUT_LOAD_WAIT_MS")):
            patcher = patch.object(target, value, new=AsyncMock() if value == "ensure_ready" else 400)
            patcher.start()
            self.addCleanup(patcher.stop)

    def tearDown(self):
        server.client = self._client

    def _layout(self, seed):
        server.client = FakeClient(seed)
        start = time.monotonic()
        result = asyncio.run(server._layout_system())
        return result, time.monotonic() - start

    def test_mismatched_app_raises(self):
        # The store still holds another (e.g. a just-deleted) app, with that app's own pages:
        # never default to FIXED.
        seed = _on(f"http://appsmith/app/zz-new/page1-{PAGE}/edit", _app("old1", "zz-old"), pages=(OTHER_PAGE,))
        with self.assertRaises(RuntimeError) as ctx:
            self._layout(seed)
        self.assertIn("has not loaded the app in the URL", str(ctx.exception))
        self.assertIn("refresh_page", str(ctx.exception))

    def test_no_app_loaded_on_editor_url_raises(self):
        # The live case after create_app from a deleted app's editor: no current application.
        with self.assertRaises(RuntimeError) as ctx:
            self._layout(_on(f"http://appsmith/app/zz-new/page1-{PAGE}/edit", None))
        self.assertIn("refresh_page", str(ctx.exception))

    def test_matching_slug_proceeds(self):
        result, _ = self._layout(_on(f"http://appsmith/app/zz-new/page1-{PAGE}/edit",
                                     _app("new1", "zz-new", "ANVIL")))
        self.assertEqual(result, "ANVIL")

    def test_matching_slug_with_entity_segment_proceeds(self):
        result, _ = self._layout(_on(f"http://appsmith/app/zz-new/page1-{PAGE}/edit/widgets/w1",
                                     _app("new1", "zz-new", "ANVIL")))
        self.assertEqual(result, "ANVIL")

    def test_matching_legacy_app_id_proceeds(self):
        result, _ = self._layout(_on(f"http://appsmith/applications/new1/pages/{PAGE}/edit",
                                     _app("new1", "zz-new", "ANVIL")))
        self.assertEqual(result, "ANVIL")

    def test_legacy_app_id_mismatch_raises(self):
        with self.assertRaises(RuntimeError):
            self._layout(_on(f"http://appsmith/applications/new1/pages/{PAGE}/edit",
                             _app("old1", "zz-new", "ANVIL")))

    def test_matching_custom_slug_page_proceeds(self):
        # customSlug belongs to the PAGE in Appsmith, never to the app: the URL's trailing base
        # page id is what identifies the page (and so the app).
        result, _ = self._layout(_on(f"http://appsmith/app/my-shop-{PAGE}/edit", _app("new1", "zz-new", "ANVIL")))
        self.assertEqual(result, "ANVIL")

    def test_custom_slug_fixed_page_stays_immediate(self):
        with patch.object(server, "LAYOUT_LOAD_WAIT_MS", 15000):
            result, elapsed = self._layout(_on(f"http://appsmith/app/my-shop-{PAGE}/edit", _app("new1", "zz-new")))
        self.assertEqual(result, "FIXED")
        self.assertLess(elapsed, 5)

    def test_renamed_app_with_stale_store_slug_proceeds(self):
        # After update_app(name=...) Appsmith rewrites the URL slug while the store's
        # currentApplication.slug stays old: the page id still matches, so no wait, no error.
        with patch.object(server, "LAYOUT_LOAD_WAIT_MS", 15000):
            result, elapsed = self._layout(_on(f"http://appsmith/app/zz-renamed/page1-{PAGE}/edit",
                                               _app("new1", "zz-old-name")))
        self.assertEqual(result, "FIXED")
        self.assertLess(elapsed, 5)

    def test_page_list_of_another_app_raises(self):
        # The store's page list still belongs to the previous app: not loaded yet.
        with self.assertRaises(RuntimeError):
            self._layout(_on(f"http://appsmith/app/zz-new/page1-{PAGE}/edit", _app("new1", "zz-new", "ANVIL"),
                             list_app="old1"))

    def test_page_not_in_the_app_raises(self):
        with self.assertRaises(RuntimeError):
            self._layout(_on(f"http://appsmith/app/zz-new/page1-{PAGE}/edit", _app("new1", "zz-new", "ANVIL"),
                             pages=("bbbbbbbbbbbbbbbbbbbbbbbb",)))

    def test_waits_until_the_url_app_loads(self):
        # The stale app is replaced by the URL's app within the bound: proceed with its layout.
        seed = _on(f"http://appsmith/app/zz-new/page1-{PAGE}/edit", _app("new1", "zz-new", "ANVIL"),
                   appLoadsAfterMs=200, staleApp=_app("old1", "zz-old"))
        result, _ = self._layout(seed)
        self.assertEqual(result, "ANVIL")

    def test_fixed_stays_immediate(self):
        # A loaded, matching app without appPositioning is FIXED, with no wait.
        with patch.object(server, "LAYOUT_LOAD_WAIT_MS", 15000):
            result, elapsed = self._layout(_on(f"http://appsmith/app/zz-new/page1-{PAGE}/edit",
                                               _app("new1", "zz-new")))
        self.assertEqual(result, "FIXED")
        self.assertLess(elapsed, 5)

    def test_non_editor_urls_unchanged(self):
        cases = {
            "dashboard": _on("http://appsmith/applications", None),
            "viewer": _on(f"http://appsmith/app/zz-new/page1-{PAGE}", _app("old1", "zz-old", "ANVIL")),
            "package editor": _on("http://appsmith/pkg/pk1/m1/edit", None),
        }
        expected = {"dashboard": "FIXED", "viewer": "ANVIL", "package editor": "FIXED"}
        with patch.object(server, "LAYOUT_LOAD_WAIT_MS", 15000):
            for name, seed in cases.items():
                with self.subTest(url=name):
                    result, elapsed = self._layout(seed)
                    self.assertEqual(result, expected[name])
                    self.assertLess(elapsed, 5)

    def test_grid_tool_refuses_on_mismatch(self):
        # A grid write must not land on whatever app the stale store holds.
        server.client = FakeClient(_on(f"http://appsmith/app/zz-new/page1-{PAGE}/edit", _app("old1", "zz-old"),
                                       pages=(OTHER_PAGE,)))
        with self.assertRaises(RuntimeError):
            asyncio.run(server.set_widget_bounds([{"widget_id": "w1", "columns": 6}]))
        self.assertEqual([a for c in server.client.calls for a in c["dispatched"]], [])


if __name__ == "__main__":
    unittest.main()
