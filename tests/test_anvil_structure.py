"""Responsive (Anvil) structure: set_section_zones and reparent_widgets on Anvil pages."""

import asyncio
import time
import copy
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from appsmith_mcp import server  # noqa: E402
from tests.snippet_harness import FakeClient, root_widget  # noqa: E402

FIXTURES = json.loads((Path(__file__).parent / "fixtures" / "anvil_layouts.json").read_text(encoding="utf-8"))


def _tree(name):
    return copy.deepcopy(FIXTURES[name])


def _anvil_seed(widgets, **extra):
    app = {"id": "a1", "name": "zz-app", "applicationDetail": {"appPositioning": {"type": "ANVIL"}}}
    seed = {"widgets": widgets, "ui": {"applications": {"currentApplication": app}}, "serveLiveDsl": True}
    seed.update(extra)
    return seed


def _dispatched(client, action_type=None):
    out = [a for c in client.calls for a in c["dispatched"]]
    return [a for a in out if action_type is None or a["type"] == action_type]


def _two_rows_in_zone():
    """one_section_two_zones with a second button B2 in its own row of Z1, below B's row."""
    tree = _tree("one_section_two_zones")
    tree["B2"] = {**copy.deepcopy(tree["B"]), "widgetId": "B2", "widgetName": "Button2"}
    tree["Z1"]["children"].append("B2")
    tree["Z1"]["layout"][0]["layout"].append({
        "layoutId": "RB2", "layoutType": "ALIGNED_WIDGET_ROW", "insertChild": True,
        "allowedWidgetTypes": ["SMALL_WIDGETS"], "maxChildLimit": 0,
        "layout": [{"widgetId": "B2", "widgetType": "WDS_BUTTON_WIDGET", "alignment": "start"}],
    })
    return tree


class _ToolTest(unittest.TestCase):
    def setUp(self):
        self._client = server.client
        patcher = patch.object(server, "ensure_ready", new=AsyncMock())
        patcher.start()
        self.addCleanup(patcher.stop)
        for name, value in (("ANVIL_CONFIRM_MS", 600), ("ANVIL_SAVE_IDLE_MS", 50)):
            p = patch.object(server, name, value)
            p.start()
            self.addCleanup(p.stop)

    def tearDown(self):
        server.client = self._client

    def _use(self, seed):
        server.client = FakeClient(seed)
        return server.client


class SectionZonesTests(_ToolTest):
    def test_zones_widths_must_sum_12(self):
        client = self._use(_anvil_seed(_tree("one_section_two_zones")))
        for widths in ([6, 5], [6, 7], [0, 12], [12, 0], [-1, 13], [6.5, 5.5], ["6", "6"], [True, 11]):
            with self.subTest(widths=widths):
                with self.assertRaises(ValueError) as ctx:
                    asyncio.run(server.set_section_zones("S", widths))
                self.assertIn("set_section_zones", str(ctx.exception))
        self.assertIn("sum to 12", str(self._raises([6, 5])))
        self.assertEqual(_dispatched(client), [])

    def test_zones_max_four(self):
        client = self._use(_anvil_seed(_tree("one_section_two_zones")))
        for widths in ([], [3, 3, 3, 2, 1], [2, 2, 2, 2, 2, 2]):
            with self.subTest(widths=widths):
                with self.assertRaises(ValueError) as ctx:
                    asyncio.run(server.set_section_zones("S", widths))
                self.assertIn("1 to 4", str(ctx.exception))
        self.assertEqual(_dispatched(client), [])

    def _raises(self, widths):
        with self.assertRaises(ValueError) as ctx:
            asyncio.run(server.set_section_zones("S", widths))
        return ctx.exception

    def test_zones_dispatch_order(self):
        client = self._use(_anvil_seed(_tree("one_section_two_zones")))
        out = asyncio.run(server.set_section_zones("Section1", [3, 6, 3]))
        types = [a["type"] for a in _dispatched(client)
                 if a["type"].startswith("ANVIL_")]
        self.assertEqual(types, ["ANVIL_SECTION_ZONES_UPDATE", "ANVIL_SPACE_DISTRIBUTION_UPDATE"])
        count = _dispatched(client, "ANVIL_SECTION_ZONES_UPDATE")[0]["payload"]
        self.assertEqual(count, {"sectionWidgetId": "S", "zoneCount": 3})
        dist = _dispatched(client, "ANVIL_SPACE_DISTRIBUTION_UPDATE")[0]["payload"]
        self.assertEqual(dist["sectionLayoutId"], "LS")
        zones = [z["zoneId"] for z in out["zones"]]
        self.assertEqual(zones[:2], ["Z1", "Z2"])
        self.assertEqual(dist["zonesDistributed"], dict(zip(zones, [3, 6, 3])))
        self.assertEqual(out["sectionId"], "S")
        self.assertEqual([z["width"] for z in out["zones"]], [3, 6, 3])
        self.assertEqual(out["addedZones"][0]["zoneId"], zones[2])
        self.assertTrue(out["persisted"])
        sec = client.last["widgets"]["S"]
        self.assertEqual(sec["spaceDistributed"], dict(zip(zones, [3, 6, 3])))
        self.assertEqual(sec["zoneCount"], 3)
        # The editor's sagas save the page: no layout PUT of our own.
        puts = [f for c in client.calls for f in c["fetches"] if f["method"] == "PUT"]
        self.assertEqual(puts, [])

    def test_zones_same_count_only_redistributes(self):
        client = self._use(_anvil_seed(_tree("one_section_two_zones")))
        out = asyncio.run(server.set_section_zones("S", [8, 4]))
        self.assertEqual(_dispatched(client, "ANVIL_SECTION_ZONES_UPDATE"), [])
        self.assertEqual(len(_dispatched(client, "ANVIL_SPACE_DISTRIBUTION_UPDATE")), 1)
        self.assertEqual(out["zones"], [{"zoneId": "Z1", "zoneName": "Zone1", "width": 8},
                                        {"zoneId": "Z2", "zoneName": "Zone2", "width": 4}])
        self.assertTrue(out["persisted"])
        self.assertNotIn("mergedZones", out)

    def test_zones_already_at_the_widths_is_applied(self):
        # The editor writes nothing when the zones already have these widths (e.g. an even
        # split right after the zone count changed): that is success, not "not applied".
        tree = _tree("one_section_two_zones")
        widths = [tree[z]["flexGrow"] for z in ("Z1", "Z2")]
        self._use(_anvil_seed(tree))
        start = time.monotonic()
        out = asyncio.run(server.set_section_zones("S", widths))
        self.assertTrue(out["persisted"], out)
        self.assertNotIn("error", out)
        self.assertLess(time.monotonic() - start, 5)

    def test_zones_count_change_landing_on_the_widths_is_applied(self):
        self._use(_anvil_seed(_tree("one_section_two_zones")))
        out = asyncio.run(server.set_section_zones("S", [4, 4, 4]))
        self.assertTrue(out["persisted"], out)
        self.assertEqual([z["width"] for z in out["zones"]], [4, 4, 4])

    def test_zones_fewer_zones_move_widgets_into_the_last_kept_zone(self):
        tree = _tree("one_section_two_zones")
        tree["P"] = {"widgetId": "P", "widgetName": "Paragraph1", "type": "WDS_PARAGRAPH_WIDGET", "parentId": "Z2",
                     "children": [], "dynamicBindingPathList": [], "dynamicTriggerPathList": []}
        tree["Z2"]["children"] = ["P"]
        tree["Z2"]["layout"][0]["layout"] = [{"layoutId": "RP", "layoutType": "ALIGNED_WIDGET_ROW", "insertChild": True,
                                              "layout": [{"widgetId": "P", "widgetType": "WDS_PARAGRAPH_WIDGET",
                                                          "alignment": "start"}]}]
        client = self._use(_anvil_seed(tree))
        out = asyncio.run(server.set_section_zones("S", [12]))
        self.assertEqual(out["zones"], [{"zoneId": "Z1", "zoneName": "Zone1", "width": 12}])
        self.assertEqual(out["mergedZones"], [{"zoneId": "Z2", "zoneName": "Zone2", "into": "Z1",
                                               "movedWidgets": ["Paragraph1"]}])
        self.assertEqual(client.last["widgets"]["P"]["parentId"], "Z1")
        self.assertNotIn("Z2", client.last["widgets"])
        self.assertTrue(out["persisted"])

    def test_zones_renames_duplicate_new_zone_names(self):
        client = self._use(_anvil_seed(_tree("one_section_two_zones"), newZoneNames=["Zone3", "Zone3"]))
        out = asyncio.run(server.set_section_zones("S", [3, 3, 3, 3]))
        names = [w["widgetName"] for w in client.last["widgets"].values()]
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual(len(out["renamedDuplicates"]), 1)
        self.assertEqual([z["width"] for z in out["zones"]], [3, 3, 3, 3])
        self.assertTrue(out["persisted"])

    def test_zones_warns_below_editor_minimum(self):
        self._use(_anvil_seed(_tree("one_section_two_zones")))
        out = asyncio.run(server.set_section_zones("S", [11, 1]))
        self.assertTrue(any("2 columns" in w for w in out["warnings"]))

    def test_zones_refuses_non_section(self):
        client = self._use(_anvil_seed(_tree("one_section_two_zones")))
        with self.assertRaises(ValueError) as ctx:
            asyncio.run(server.set_section_zones("Z1", [6, 6]))
        self.assertIn("not a SECTION_WIDGET", str(ctx.exception))
        with self.assertRaises(ValueError) as ctx:
            asyncio.run(server.set_section_zones("nope", [6, 6]))
        self.assertIn("not found", str(ctx.exception))
        self.assertEqual([a for a in _dispatched(client) if a["type"].startswith("ANVIL_")], [])

    def test_zones_reports_unconfirmed_save(self):
        self._use(_anvil_seed(_tree("one_section_two_zones"), serveLiveDsl=False))
        out = asyncio.run(server.set_section_zones("S", [8, 4]))
        self.assertFalse(out["persisted"])
        self.assertIn("not confirmed", out["error"])

    def test_zones_refused_on_fixed(self):
        app = {"id": "a1", "name": "App", "applicationDetail": {"appPositioning": {"type": "FIXED"}}}
        client = self._use({"widgets": {"0": root_widget()}, "ui": {"applications": {"currentApplication": app}}})
        with self.assertRaises(ValueError) as ctx:
            asyncio.run(server.set_section_zones("S", [6, 6]))
        self.assertIn("responsive (Anvil)", str(ctx.exception))
        self.assertEqual(_dispatched(client), [])


class AnvilMoveTests(_ToolTest):
    def test_anvil_move_dispatches_move_widget(self):
        client = self._use(_anvil_seed(_tree("one_section_two_zones")))
        out = asyncio.run(server.reparent_widgets([{"widget_id": "Button1", "parent_id": "Z2"}]))
        moves = _dispatched(client, "ANVIL_MOVE_WIDGET")
        self.assertEqual(len(moves), 1)
        p = moves[0]["payload"]
        self.assertEqual(p["movedWidgets"], [{"widgetId": "B", "type": "WDS_BUTTON_WIDGET", "parentId": "Z1"}])
        self.assertEqual(p["dragMeta"], {"draggedOn": "ZONE"})
        self.assertEqual(p["highlight"]["canvasId"], "Z2")
        self.assertEqual(p["highlight"]["layoutOrder"], ["LZ2"])
        self.assertEqual(p["highlight"]["rowIndex"], 0)
        r = out[0]
        self.assertEqual(r["widgetId"], "B")
        self.assertEqual(r["from"], "Z1")
        self.assertEqual(r["effectiveParentId"], "Z2")
        self.assertTrue(r["layoutId"])
        self.assertTrue(r["persisted"])
        self.assertEqual(client.last["widgets"]["B"]["parentId"], "Z2")
        self.assertEqual([a["type"] for a in _dispatched(client)], ["ANVIL_MOVE_WIDGET"])
        puts = [f for c in client.calls for f in c["fetches"] if f["method"] == "PUT"]
        self.assertEqual(puts, [])

    def test_anvil_move_new_parent_id_is_an_alias(self):
        client = self._use(_anvil_seed(_tree("one_section_two_zones")))
        out = asyncio.run(server.reparent_widgets([{"widget_id": "B", "new_parent_id": "Z2"}]))
        self.assertEqual(out[0]["effectiveParentId"], "Z2")
        self.assertEqual(len(_dispatched(client, "ANVIL_MOVE_WIDGET")), 1)

    def test_anvil_move_refuses_grid_args(self):
        client = self._use(_anvil_seed(_tree("one_section_two_zones")))
        with self.assertRaises(ValueError) as ctx:
            asyncio.run(server.reparent_widgets([{"widget_id": "B", "parent_id": "Z2", "left": 3, "top": 0}]))
        self.assertIn("responsive pages have no grid position; pass parent_id/after/before", str(ctx.exception))
        with self.assertRaises(ValueError):
            asyncio.run(server.reparent_widgets([{"widget_id": "B", "parent_id": "Z2", "new_parent_id": "Z1"}]))
        self.assertEqual(_dispatched(client), [])

    def test_anvil_move_after_sibling_in_same_zone(self):
        # The highlight is computed as the saga sees it: B is out of Z1 first, and its emptied
        # row with it, so "after B2" is row 1, not row 2.
        client = self._use(_anvil_seed(_two_rows_in_zone()))
        out = asyncio.run(server.reparent_widgets([{"widget_id": "B", "after": "B2"}]))
        h = _dispatched(client, "ANVIL_MOVE_WIDGET")[0]["payload"]["highlight"]
        self.assertEqual(h["canvasId"], "Z1")
        self.assertEqual(h["layoutOrder"], ["LZ1"])
        self.assertEqual(h["rowIndex"], 1)
        self.assertTrue(out[0]["persisted"])
        rows = client.last["widgets"]["Z1"]["layout"][0]["layout"]
        self.assertEqual([r["layout"][0]["widgetId"] for r in rows], ["B2", "B"])

    def test_anvil_move_refusals_per_entry(self):
        client = self._use(_anvil_seed(_tree("one_section_two_zones")))
        out = asyncio.run(server.reparent_widgets([
            {"widget_id": "nope", "parent_id": "Z2"},
            {"widget_id": "S", "parent_id": "Z2"},
            {"widget_id": "B", "after": "B"},
            {"widget_id": "M", "parent_id": "Z2"},
            {"widget_id": "B"},
            {"widget_id": "B", "parent_id": "Z2"},
        ]))
        self.assertIn("not found", out[0]["error"])
        self.assertIn("SECTION_WIDGET", out[1]["error"])
        self.assertIn("itself", out[2]["error"])
        self.assertIn("detached", out[3]["error"])
        self.assertIn("parent_id, after or before", out[4]["error"])
        self.assertTrue(out[5]["persisted"])
        for r in out[:5]:
            self.assertFalse(r["persisted"])
        self.assertEqual(len(_dispatched(client, "ANVIL_MOVE_WIDGET")), 1)

    def test_anvil_move_refuses_into_own_subtree(self):
        client = self._use(_anvil_seed(_tree("card_in_zone")))
        out = asyncio.run(server.reparent_widgets([{"widget_id": "C", "parent_id": "C"}]))
        self.assertIn("inside itself", out[0]["error"])
        self.assertEqual(_dispatched(client, "ANVIL_MOVE_WIDGET"), [])

    def test_anvil_move_reports_removed_section(self):
        # Moving the only widget out of a single-zone section: the saga deletes the emptied zone
        # and its section, and the result says so.
        tree = _tree("one_section_two_zones")
        tree["S"]["children"] = ["Z1"]
        tree["S"]["layout"][0]["layout"] = tree["S"]["layout"][0]["layout"][:1]
        del tree["Z2"]
        tree["0"]["children"].append("S2")
        tree["0"]["layout"][0]["layout"].append({"layoutId": "RS2", "layoutType": "WIDGET_ROW", "insertChild": True,
                                                 "maxChildLimit": 1, "layout": [{"widgetId": "S2", "widgetType": "SECTION_WIDGET", "alignment": "start"}]})
        tree["S2"] = {**copy.deepcopy(_tree("one_section_two_zones")["S"]), "widgetId": "S2", "widgetName": "Section2",
                      "children": ["Z9"], "zoneCount": 1}
        tree["S2"]["layout"][0]["layoutId"] = "LS2"
        tree["S2"]["layout"][0]["layout"] = [{"widgetId": "Z9", "widgetType": "ZONE_WIDGET", "alignment": "start"}]
        tree["Z9"] = {**copy.deepcopy(_tree("one_section_two_zones")["Z2"]), "widgetId": "Z9", "widgetName": "Zone9",
                      "parentId": "S2"}
        tree["Z9"]["layout"][0]["layoutId"] = "LZ9"
        client = self._use(_anvil_seed(tree))
        out = asyncio.run(server.reparent_widgets([{"widget_id": "B", "parent_id": "Z9"}]))
        removed = {r["widgetId"] for r in out[0]["removed"]}
        self.assertEqual(removed, {"Z1", "S"})
        self.assertTrue(out[0]["persisted"])
        self.assertNotIn("S", client.last["widgets"])

    def test_anvil_move_reports_unconfirmed_save(self):
        self._use(_anvil_seed(_tree("one_section_two_zones"), serveLiveDsl=False))
        out = asyncio.run(server.reparent_widgets([{"widget_id": "B", "parent_id": "Z2"}]))
        self.assertFalse(out[0]["persisted"])
        self.assertIn("not confirmed", out[0]["error"])

    def test_fixed_reparent_unchanged(self):
        app = {"id": "a1", "name": "App", "applicationDetail": {"appPositioning": {"type": "FIXED"}}}
        widgets = {
            "0": root_widget(["w1", "c1"]),
            "w1": {"widgetId": "w1", "widgetName": "Btn", "type": "BUTTON_WIDGET", "parentId": "0", "children": [],
                   "dynamicBindingPathList": [], "dynamicTriggerPathList": []},
            "c1": {"widgetId": "c1", "widgetName": "Box", "type": "CONTAINER_WIDGET", "parentId": "0",
                   "children": ["cv1"], "dynamicBindingPathList": [], "dynamicTriggerPathList": []},
            "cv1": {"widgetId": "cv1", "widgetName": "Canvas1", "type": "CANVAS_WIDGET", "parentId": "c1",
                    "children": [], "dynamicBindingPathList": [], "dynamicTriggerPathList": []},
        }
        client = self._use({"widgets": widgets, "ui": {"applications": {"currentApplication": app}}})
        out = asyncio.run(server.reparent_widgets([{"widget_id": "w1", "new_parent_id": "c1"}]))
        types = [a["type"] for a in _dispatched(client)]
        self.assertNotIn("ANVIL_MOVE_WIDGET", types)
        self.assertIn("BATCH_UPDATE_WIDGET_PROPERTY", types)
        self.assertEqual(out[0]["newParent"], "cv1")
        self.assertEqual(out[0]["redirectedToInnerCanvas"], "cv1")
        self.assertTrue(out[0]["persisted"])
        self.assertEqual(client.last["widgets"]["w1"]["parentId"], "cv1")


if __name__ == "__main__":
    unittest.main()
