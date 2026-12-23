"""Layout switch refusal and grid-only tool guards on responsive (Anvil) apps."""

import asyncio
import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from appsmith_mcp import server  # noqa: E402
from appsmith_mcp.layout_guard import GRID_HINTS  # noqa: E402
from tests.snippet_harness import FakeClient, root_widget  # noqa: E402

# Tool name -> kwargs that satisfy its signature (the guard runs before any snippet).
GRID_CALLS = {
    "set_widget_bounds": {"updates": []},
    "check_layout": {},
    "reset_widget_tree": {"container_id": "c1"},
    "manage_tabs": {"widget_id": "t1"},
    "lint_design": {},
}


def _seed(positioning):
    app = {"id": "a1", "name": "App",
           "applicationDetail": {"appPositioning": {"type": positioning}}}
    return {"widgets": {"0": root_widget()}, "ui": {"applications": {"currentApplication": app}}}


def _dispatched(client):
    return [a["type"] for c in client.calls for a in c["dispatched"]]


class LayoutGuardTests(unittest.TestCase):
    def setUp(self):
        self._client = server.client
        patcher = patch.object(server, "ensure_ready", new=AsyncMock())
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        server.client = self._client

    def _use(self, positioning):
        server.client = FakeClient(_seed(positioning))
        return server.client

    def test_update_app_refuses_layout_switch(self):
        client = self._use("FIXED")
        with self.assertRaises(ValueError) as ctx:
            asyncio.run(server.update_app(positioning={"type": "ANVIL"}))
        self.assertIn("cannot change the layout system", str(ctx.exception))
        self.assertNotIn("UPDATE_APPLICATION", _dispatched(client))

    def test_update_app_allows_same_layout(self):
        client = self._use("FIXED")
        asyncio.run(server.update_app(positioning={"type": "FIXED"}))
        self.assertIn("UPDATE_APPLICATION", _dispatched(client))

    def test_update_app_same_layout_any_case(self):
        # Task 2 minor: the comparison ignores case, so "fixed" on a FIXED app is not a switch.
        client = self._use("FIXED")
        out = asyncio.run(server.update_app(positioning={"type": "fixed"}))
        self.assertIn("UPDATE_APPLICATION", _dispatched(client))
        self.assertEqual(out["applied"]["applicationDetail"]["appPositioning"], {"type": "FIXED"})

    def test_grid_tools_refuse_on_anvil(self):
        for tool, hint in GRID_HINTS.items():
            with self.subTest(tool=tool):
                client = self._use("ANVIL")
                with self.assertRaises(ValueError) as ctx:
                    asyncio.run(getattr(server, tool)(**GRID_CALLS[tool]))
                self.assertIn(f"{tool} works on fixed-layout pages only", str(ctx.exception))
                self.assertIn("responsive (Anvil) layout", str(ctx.exception))
                self.assertIn(hint, str(ctx.exception))
                self.assertEqual(_dispatched(client), [])

    def test_manage_tabs_hint_points_at_wds_tabs(self):
        hint = GRID_HINTS["manage_tabs"]
        self.assertIn("add_widgets", hint)
        self.assertIn("WDS_TABS_WIDGET", hint)
        self.assertIn("update_widgets", hint)

    def test_add_widgets_not_refused_on_anvil(self):
        self._use("ANVIL")
        self.assertEqual(asyncio.run(server.add_widgets([])), [])

    def test_grid_hints_cover_the_five_tools(self):
        self.assertEqual(set(GRID_HINTS), set(GRID_CALLS))

    def test_no_temporary_guards_left(self):
        # Every tool that once waited for responsive support now has its own Anvil path
        # (tests/test_anvil_misc_tools.py); only the grid-only tools are still refused.
        import appsmith_mcp.layout_guard as guard
        self.assertFalse(hasattr(guard, "PENDING_HINT"))

    def test_grid_tools_unchanged_on_fixed(self):
        client = self._use("FIXED")
        seed = client.seed
        seed["widgets"]["w1"] = {
            "widgetId": "w1", "widgetName": "Btn", "type": "BUTTON_WIDGET", "parentId": "0",
            "leftColumn": 0, "rightColumn": 8, "topRow": 0, "bottomRow": 4,
            "parentColumnSpace": 10, "parentRowSpace": 10,
            "dynamicBindingPathList": [], "dynamicTriggerPathList": [],
        }
        seed["widgets"]["0"]["children"] = ["w1"]
        asyncio.run(server.set_widget_bounds([{"widget_id": "w1", "columns": 6}]))
        self.assertIn("WIDGET_RESIZE", _dispatched(client))


if __name__ == "__main__":
    unittest.main()
