"""add_widgets on responsive (Anvil) pages: drop-target highlights and the tool itself."""

import asyncio
import copy
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from appsmith_mcp import server  # noqa: E402
from appsmith_mcp.anvil_types import CLASSIC_TO_WDS, NO_WDS_EQUIVALENT, resolve_wds_type  # noqa: E402
from appsmith_mcp.snippets import ANVIL_TARGET_JS  # noqa: E402
from tests.snippet_harness import FakeClient, root_widget  # noqa: E402

FIXTURES = json.loads((Path(__file__).parent / "fixtures" / "anvil_layouts.json").read_text(encoding="utf-8"))


def _tree(name):
    return copy.deepcopy(FIXTURES[name])


def _target(widgets, spec):
    """Run the pure `__anvilTarget` helper in Node against a widget map."""
    client = FakeClient({"widgets": widgets})
    return asyncio.run(client.run_snippet(
        "__anvilTarget(W, SPEC)",
        json_constants={"W": widgets, "SPEC": spec},
        js_helpers={"__anvilTarget": ANVIL_TARGET_JS},
    ))


def _anvil_seed(widgets, **extra):
    app = {"id": "a1", "name": "zz-app", "applicationDetail": {"appPositioning": {"type": "ANVIL"}}}
    seed = {
        "widgets": widgets,
        "ui": {"applications": {"currentApplication": app}},
        "defaults": {t: (s.get("defaults") or {}) for t, s in server.WIDGET_PROPS.items()
                     if t.startswith("WDS_") or t in ("ZONE_WIDGET", "SECTION_WIDGET")},
        "serveLiveDsl": True,
    }
    seed.update(extra)
    return seed


def _dispatched(client, action_type=None):
    out = [a for c in client.calls for a in c["dispatched"]]
    return [a for a in out if action_type is None or a["type"] == action_type]


class HighlightTests(unittest.TestCase):
    def test_highlight_empty_page_first_row(self):
        t = _target(_tree("empty_page"), {})
        self.assertNotIn("error", t)
        self.assertEqual(t["draggedOn"], "MAIN_CANVAS")
        self.assertEqual(t["effectiveParentId"], "0")
        h = t["highlight"]
        self.assertEqual(h["canvasId"], "0")
        self.assertEqual(h["layoutId"], "L0")
        self.assertEqual(h["layoutOrder"], ["L0"])
        self.assertEqual(h["rowIndex"], 0)
        self.assertEqual(h["alignment"], "start")

    def test_highlight_append_to_page(self):
        t = _target(_tree("one_section_two_zones"), {})
        self.assertEqual(t["draggedOn"], "MAIN_CANVAS")
        self.assertEqual(t["highlight"]["rowIndex"], 1)
        self.assertEqual(t["highlight"]["layoutOrder"], ["L0"])

    def test_highlight_into_zone(self):
        tree = _tree("one_section_two_zones")
        t = _target(tree, {"parent_id": "Z1"})
        self.assertEqual(t["draggedOn"], "ZONE")
        self.assertEqual(t["effectiveParentId"], "Z1")
        self.assertEqual(t["highlight"]["canvasId"], "Z1")
        self.assertEqual(t["highlight"]["layoutOrder"], ["LZ1"])
        self.assertEqual(t["highlight"]["rowIndex"], 1)
        empty = _target(tree, {"parent_id": "Z2"})
        self.assertEqual(empty["highlight"]["rowIndex"], 0)
        # A widget name works as well as an id.
        by_name = _target(tree, {"parent_id": "Zone2"})
        self.assertEqual(by_name["highlight"]["canvasId"], "Z2")

    def test_highlight_into_section_adds_zone(self):
        t = _target(_tree("one_section_two_zones"), {"parent_id": "S"})
        self.assertEqual(t["draggedOn"], "SECTION")
        self.assertEqual(t["highlight"]["canvasId"], "S")
        self.assertEqual(t["highlight"]["layoutOrder"], ["LS"])
        self.assertEqual(t["highlight"]["rowIndex"], 2)

    def test_highlight_after_sibling(self):
        tree = _tree("one_section_two_zones")
        # B sits in row 0 of Z1: "after" means a new row right below that row.
        t = _target(tree, {"after": "B"})
        self.assertEqual(t["draggedOn"], "ZONE")
        self.assertEqual(t["highlight"]["canvasId"], "Z1")
        self.assertEqual(t["highlight"]["layoutOrder"], ["LZ1"])
        self.assertEqual(t["highlight"]["rowIndex"], 0 + 1)
        self.assertEqual(_target(tree, {"before": "B"})["highlight"]["rowIndex"], 0)
        # A section's row on the page.
        s = _target(tree, {"after": "S"})
        self.assertEqual(s["draggedOn"], "MAIN_CANVAS")
        self.assertEqual(s["highlight"]["layoutOrder"], ["L0"])
        self.assertEqual(s["highlight"]["rowIndex"], 1)
        # A zone's slot in its section.
        z = _target(tree, {"before": "Z2"})
        self.assertEqual(z["draggedOn"], "SECTION")
        self.assertEqual(z["highlight"]["canvasId"], "S")
        self.assertEqual(z["highlight"]["rowIndex"], 1)

    def test_highlight_after_and_before_together_refused(self):
        t = _target(_tree("one_section_two_zones"), {"after": "B", "before": "B"})
        self.assertIn("error", t)

    def test_highlight_modal_target(self):
        t = _target(_tree("one_section_two_zones"), {"parent_id": "M"})
        self.assertEqual(t["draggedOn"], "MAIN_CANVAS")
        self.assertEqual(t["effectiveParentId"], "M")
        self.assertEqual(t["highlight"]["canvasId"], "M")
        self.assertEqual(t["highlight"]["layoutOrder"], ["LM"])
        self.assertEqual(t["highlight"]["rowIndex"], 0)

    def test_highlight_card_targets_inner_zone(self):
        t = _target(_tree("card_in_zone"), {"parent_id": "C"})
        self.assertEqual(t["draggedOn"], "ZONE")
        self.assertEqual(t["effectiveParentId"], "CZ")
        self.assertEqual(t["highlight"]["canvasId"], "CZ")
        self.assertEqual(t["highlight"]["layoutOrder"], ["LCZ"])
        self.assertEqual(t["highlight"]["rowIndex"], 0)

    def test_highlight_after_card_inner_zone_refused(self):
        # The Card's inner zone sits in the Card's WIDGET_COLUMN, which is not a drop target: a
        # widget dropped there is saved but never rendered. Refuse and say what to pass instead.
        tree = _tree("card_in_zone")
        for key in ("after", "before"):
            with self.subTest(key=key):
                t = _target(tree, {key: "CZ"})
                self.assertEqual(set(t), {"error"})
                self.assertIn("Zone3", t["error"])
                self.assertIn("not a drop target", t["error"])
                self.assertIn("parent_id=Card1", t["error"])
                self.assertIn("after=Card1", t["error"])

    def test_highlight_after_card_next_to_card(self):
        # After a Card: a new row right below the Card's row, in the Card's parent zone.
        t = _target(_tree("card_in_zone"), {"after": "C"})
        self.assertNotIn("error", t)
        self.assertEqual(t["draggedOn"], "ZONE")
        self.assertEqual(t["effectiveParentId"], "Z1")
        self.assertEqual(t["highlight"]["canvasId"], "Z1")
        self.assertEqual(t["highlight"]["layoutOrder"], ["LZ1"])
        self.assertEqual(t["highlight"]["rowIndex"], 2)  # RB is row 0, the Card's row RC is row 1

    def test_highlight_detached_widget_goes_to_page(self):
        t = _target(_tree("one_section_two_zones"), {"detach": True})
        self.assertEqual(t["draggedOn"], "MAIN_CANVAS")
        self.assertEqual(t["highlight"]["canvasId"], "0")
        refused = _target(_tree("one_section_two_zones"), {"detach": True, "parent_id": "Z1"})
        self.assertIn("error", refused)

    def test_anvil_add_refuses_fifth_zone(self):
        t = _target(_tree("full_section"), {"parent_id": "S"})
        self.assertIn("error", t)
        self.assertIn("4 zones", t["error"])
        after_zone = _target(_tree("full_section"), {"after": "Z2"})
        self.assertIn("4 zones", after_zone["error"])

    def test_anvil_add_refuses_non_container_parent(self):
        t = _target(_tree("one_section_two_zones"), {"parent_id": "B"})
        self.assertEqual(t, {"error": "Button1 is not a drop target"})

    def test_highlight_unknown_widget(self):
        t = _target(_tree("one_section_two_zones"), {"parent_id": "nope"})
        self.assertIn("not found", t["error"])


class ResolveTypeTests(unittest.TestCase):
    def test_classic_map_is_the_editor_map(self):
        self.assertEqual(CLASSIC_TO_WDS["TABLE_WIDGET_V2"], "WDS_TABLE_WIDGET")
        self.assertEqual(CLASSIC_TO_WDS["TEXT_WIDGET"], "WDS_PARAGRAPH_WIDGET")
        self.assertEqual(len(CLASSIC_TO_WDS), 33)

    def test_resolve(self):
        self.assertEqual(resolve_wds_type("WDS_BUTTON_WIDGET"), ("WDS_BUTTON_WIDGET", None))
        self.assertEqual(resolve_wds_type("ZONE_WIDGET"), ("ZONE_WIDGET", None))
        wds, warning = resolve_wds_type("TABLE_WIDGET_V2")
        self.assertEqual(wds, "WDS_TABLE_WIDGET")
        self.assertIn("TABLE_WIDGET_V2", warning)
        for wtype in ("CONTAINER_WIDGET", "IMAGE_WIDGET", "ICON_WIDGET", "TABS_WIDGET",
                      "LIST_WIDGET_V2", "FORM_WIDGET", "IFRAME_WIDGET"):
            self.assertIn(wtype, NO_WDS_EQUIVALENT)
            with self.assertRaises(ValueError):
                resolve_wds_type(wtype)
        self.assertIn("WDS_TABS_WIDGET", NO_WDS_EQUIVALENT["TABS_WIDGET"])
        with self.assertRaises(ValueError):
            resolve_wds_type("SOME_UNKNOWN_WIDGET")

    def test_list_view_is_added_with_a_warning(self):
        # Seen live (2026-12-10): its rows never resolve currentItem and the first row crashes.
        wds, warning = resolve_wds_type("WDS_LIST_VIEW_WIDGET")
        self.assertEqual(wds, "WDS_LIST_VIEW_WIDGET")
        self.assertIn("currentItem", warning)
        self.assertIn("set_section_zones", warning)
        self.assertNotIn("WDS_LIST_VIEW_WIDGET if", NO_WDS_EQUIVALENT["LIST_WIDGET_V2"])


class AnvilAddWidgetsToolTests(unittest.TestCase):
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

    def test_anvil_add_dispatches_add_new_widget(self):
        client = self._use(_anvil_seed(_tree("empty_page")))
        out = asyncio.run(server.add_widgets([
            {"widget_type": "TABLE_WIDGET_V2"},
            {"widget_type": "WDS_BUTTON_WIDGET"},
        ]))
        adds = _dispatched(client, "ANVIL_ADD_NEW_WIDGET")
        self.assertEqual(len(adds), 2)
        first = adds[0]["payload"]
        self.assertEqual(first["newWidget"]["type"], "WDS_TABLE_WIDGET")
        self.assertFalse(first["newWidget"]["detachFromLayout"])
        self.assertEqual(first["dragMeta"], {"draggedOn": "MAIN_CANVAS", "draggedWidgetTypes": "WIDGETS"})
        self.assertEqual(first["highlight"]["canvasId"], "0")
        self.assertEqual(first["highlight"]["rowIndex"], 0)
        # The second drop is computed against the page as the first one left it.
        self.assertEqual(adds[1]["payload"]["highlight"]["rowIndex"], 1)
        self.assertEqual([r["type"] for r in out], ["WDS_TABLE_WIDGET", "WDS_BUTTON_WIDGET"])
        self.assertTrue(any("TABLE_WIDGET_V2" in w for w in out[0]["warnings"]))
        self.assertNotIn("warnings", out[1])
        for r in out:
            self.assertTrue(r["persisted"])
            self.assertTrue(r["layoutId"])
            self.assertIn(r["widgetId"], client.last["widgets"])
        # The editor's saga saves by itself: no explicit layout PUT from us.
        puts = [f for c in client.calls for f in c["fetches"] if f["method"] == "PUT"]
        self.assertEqual(puts, [])

    def test_anvil_add_modal_is_detached(self):
        client = self._use(_anvil_seed(_tree("empty_page")))
        out = asyncio.run(server.add_widgets([{"widget_type": "MODAL_WIDGET", "name": "dlgEdit"}]))
        payload = _dispatched(client, "ANVIL_ADD_NEW_WIDGET")[0]["payload"]
        self.assertEqual(payload["newWidget"]["type"], "WDS_MODAL_WIDGET")
        self.assertTrue(payload["newWidget"]["detachFromLayout"])
        self.assertEqual(out[0]["widgetName"], "dlgEdit")
        self.assertEqual(out[0]["effectiveParentId"], "0")

    def test_anvil_add_refuses_grid_args(self):
        client = self._use(_anvil_seed(_tree("empty_page")))
        with self.assertRaises(ValueError) as ctx:
            asyncio.run(server.add_widgets([{"widget_type": "WDS_BUTTON_WIDGET", "left": 2, "columns": 8}]))
        self.assertIn("responsive pages have no grid position; pass parent_id/after/before", str(ctx.exception))
        self.assertEqual(_dispatched(client), [])

    def test_anvil_add_refuses_no_equivalent(self):
        client = self._use(_anvil_seed(_tree("empty_page")))
        with self.assertRaises(ValueError) as ctx:
            asyncio.run(server.add_widgets([{"widget_type": "IFRAME_WIDGET"}]))
        self.assertIn("IFRAME_WIDGET has no responsive equivalent", str(ctx.exception))
        self.assertIn(NO_WDS_EQUIVALENT["IFRAME_WIDGET"], str(ctx.exception))
        self.assertEqual(_dispatched(client), [])

    def test_anvil_add_refuses_bad_target_per_entry(self):
        client = self._use(_anvil_seed(_tree("one_section_two_zones")))
        out = asyncio.run(server.add_widgets([
            {"widget_type": "WDS_PARAGRAPH_WIDGET", "parent_id": "B"},
            {"widget_type": "WDS_PARAGRAPH_WIDGET", "parent_id": "Z2"},
        ]))
        self.assertEqual(out[0]["error"], "Button1 is not a drop target")
        self.assertTrue(out[1]["persisted"])
        self.assertEqual(out[1]["effectiveParentId"], "Z2")
        self.assertEqual(len(_dispatched(client, "ANVIL_ADD_NEW_WIDGET")), 1)

    def test_anvil_add_after_card_inner_zone_not_dispatched(self):
        client = self._use(_anvil_seed(_tree("card_in_zone")))
        out = asyncio.run(server.add_widgets([{"widget_type": "WDS_PARAGRAPH_WIDGET", "after": "CZ"}]))
        self.assertIn("not a drop target", out[0]["error"])
        self.assertFalse(out[0]["persisted"])
        self.assertEqual(_dispatched(client, "ANVIL_ADD_NEW_WIDGET"), [])

    def test_anvil_add_applies_props_and_name(self):
        client = self._use(_anvil_seed(_tree("one_section_two_zones")))
        out = asyncio.run(server.add_widgets([{
            "widget_type": "WDS_BUTTON_WIDGET", "parent_id": "Z2", "name": "btnSave", "new_id": "nb1",
            "props": {"text": "Save", "onClick": "{{showAlert('saved')}}"},
        }]))
        r = out[0]
        self.assertEqual(r["widgetId"], "nb1")
        self.assertEqual(r["widgetName"], "btnSave")
        self.assertEqual(r["effectiveParentId"], "Z2")
        self.assertTrue(r["persisted"])
        self.assertIn("applied", r)
        w = client.last["widgets"]["nb1"]
        self.assertEqual(w["widgetName"], "btnSave")
        self.assertEqual(w["text"], "Save")
        self.assertIn({"key": "onClick"}, w["dynamicTriggerPathList"])
        batch = _dispatched(client, "BATCH_UPDATE_WIDGET_PROPERTY")
        self.assertEqual(batch[0]["payload"]["widgetId"], "nb1")

    def test_anvil_add_refuses_taken_name(self):
        client = self._use(_anvil_seed(_tree("one_section_two_zones")))
        out = asyncio.run(server.add_widgets([
            {"widget_type": "WDS_BUTTON_WIDGET", "parent_id": "Z2", "name": "Button1", "new_id": "nb1"},
        ]))
        self.assertIn("Button1", out[0]["nameError"])
        self.assertNotEqual(client.last["widgets"]["nb1"]["widgetName"], "Button1")

    def test_anvil_add_renames_duplicate_names(self):
        # The editor names the card's inner zone without seeing the zone it made in the same
        # drop, so two zones can share a name. add_widgets makes the new one unique.
        seed = _anvil_seed(_tree("one_section_two_zones"),
                           anvilChildren={"WDS_CARD_WIDGET": [{"type": "ZONE_WIDGET", "widgetName": "Zone1"}]})
        client = self._use(seed)
        out = asyncio.run(server.add_widgets([{"widget_type": "WDS_CARD_WIDGET", "parent_id": "Z2", "new_id": "card1"}]))
        names = [w["widgetName"] for w in client.last["widgets"].values()]
        self.assertEqual(len(names), len(set(names)))
        renamed = out[0]["renamedDuplicates"]
        self.assertEqual(len(renamed), 1)
        self.assertEqual(renamed[0]["from"], "Zone1")
        # The pre-existing zone keeps its name; the new inner zone is renamed.
        self.assertEqual(client.last["widgets"]["Z1"]["widgetName"], "Zone1")
        self.assertNotEqual(client.last["widgets"][renamed[0]["widgetId"]]["widgetName"], "Zone1")
        self.assertEqual(out[0]["innerZoneId"], renamed[0]["widgetId"])
        self.assertTrue(out[0]["persisted"])

    def test_anvil_add_reports_unconfirmed_save(self):
        client = self._use(_anvil_seed(_tree("empty_page"), serveLiveDsl=False))
        out = asyncio.run(server.add_widgets([{"widget_type": "WDS_BUTTON_WIDGET"}]))
        self.assertFalse(out[0]["persisted"])
        self.assertIn("not confirmed", out[0]["error"])

    def test_fixed_add_unchanged(self):
        app = {"id": "a1", "name": "App", "applicationDetail": {"appPositioning": {"type": "FIXED"}}}
        client = self._use({"widgets": {"0": root_widget()}, "ui": {"applications": {"currentApplication": app}}})
        out = asyncio.run(server.add_widgets([{"widget_type": "BUTTON_WIDGET", "left": 2, "top": 1}]))
        types = [a["type"] for a in _dispatched(client)]
        self.assertIn("WIDGET_ADD_CHILD", types)
        self.assertNotIn("ANVIL_ADD_NEW_WIDGET", types)
        self.assertEqual(out[0]["type"], "BUTTON_WIDGET")
        self.assertTrue(out[0]["persisted"])

    def test_fixed_modal_rename_rewrites_both_ref_styles(self):
        # Seen live (2026-12-10): this Appsmith writes the skeleton buttons as
        # `closeModal(Modal1.name)`, which the rename left pointing at a modal that no longer exists.
        app = {"id": "a1", "name": "App", "applicationDetail": {"appPositioning": {"type": "FIXED"}}}
        client = self._use({"widgets": {"0": root_widget()}, "ui": {"applications": {"currentApplication": app}},
                            "classicChildren": {"MODAL_WIDGET": [
                                {"type": "ICON_BUTTON_WIDGET", "props": {"onClick": "{{closeModal(${self}.name);}}"}},
                                {"type": "BUTTON_WIDGET", "props": {"onClick": "{{closeModal('${self}');}}"}}]}})
        out = asyncio.run(server.add_widgets([{"widget_type": "MODAL_WIDGET", "name": "mdlFixo"}]))
        self.assertEqual(out[0]["rewroteModalRefs"], 2)
        clicks = sorted(w["onClick"] for w in client.seed["widgets"].values() if w.get("parentId") == out[0]["widgetId"])
        self.assertEqual(clicks, ["{{closeModal('mdlFixo');}}", "{{closeModal(mdlFixo.name);}}"])


if __name__ == "__main__":
    unittest.main()
