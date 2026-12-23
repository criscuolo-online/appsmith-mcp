"""get_render_health finds rendered widgets on fixed and responsive (Anvil) pages."""

import asyncio
import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from appsmith_mcp import server  # noqa: E402
from tests.snippet_harness import FakeClient, root_widget  # noqa: E402

ARTBOARD = {"match": [".t--canvas-artboard"], "width": 1200, "height": 800}


def _w(wid, name, wtype, parent, **extra):
    return {"widgetId": wid, "widgetName": name, "type": wtype, "parentId": parent, "children": [],
            "dynamicBindingPathList": [], "dynamicTriggerPathList": [], **extra}


class RenderHealthTests(unittest.TestCase):
    def setUp(self):
        self._client = server.client
        patcher = patch.object(server, "ensure_ready", new=AsyncMock())
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        server.client = self._client

    def _health(self, widgets, dom):
        server.client = FakeClient({"widgets": widgets, "dom": [ARTBOARD, *dom],
                                    "ui": {"debugger": {"errors": {}}}})
        return asyncio.run(server.get_render_health())

    def test_anvil_widgets_are_found_by_their_wrapper(self):
        # Anvil renders leaf widgets in `#anvil_widget_<id>` only; containers also carry the
        # classic `.appsmith_widget_<id>` class.
        widgets = {
            "0": root_widget(["S", "M"]),
            "S": _w("S", "Section1", "SECTION_WIDGET", "0", children=["Z"]),
            "Z": _w("Z", "Zone1", "ZONE_WIDGET", "S", children=["P"]),
            "P": _w("P", "Paragraph1", "WDS_PARAGRAPH_WIDGET", "Z", text="Hello"),
            "M": _w("M", "Modal1", "WDS_MODAL_WIDGET", "0", children=["MS"], detachFromLayout=True),
            "MS": _w("MS", "Section2", "SECTION_WIDGET", "M"),
        }
        dom = [
            {"match": [".appsmith_widget_S", "#anvil_widget_S"], "width": 1000, "height": 60, "text": "Hello"},
            {"match": [".appsmith_widget_Z", "#anvil_widget_Z"], "width": 1000, "height": 60, "text": "Hello"},
            {"match": ["#anvil_widget_P"], "width": 1000, "height": 30, "text": "Hello"},
        ]
        health = self._health(widgets, dom)
        self.assertEqual(health["problems"], [])
        self.assertEqual(health["widgetsRendered"], 3)
        self.assertEqual({e["id"] for e in health["expected"]}, {"M", "MS"})

    def test_fixed_widget_missing_is_still_a_problem(self):
        widgets = {"0": root_widget(["B"]), "B": _w("B", "Button1", "BUTTON_WIDGET", "0")}
        health = self._health(widgets, [])
        self.assertEqual([p["issue"] for p in health["problems"]], ["missingFromDom"])


if __name__ == "__main__":
    unittest.main()
