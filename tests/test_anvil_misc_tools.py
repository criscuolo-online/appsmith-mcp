"""Custom widgets, clear_canvas, export/import and module instances on responsive (Anvil) pages."""

import asyncio
import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from appsmith_mcp import server  # noqa: E402
from tests.snippet_harness import FakeClient, root_widget  # noqa: E402

FIXTURES = json.loads((Path(__file__).parent / "fixtures" / "anvil_layouts.json").read_text(encoding="utf-8"))
OK = {"responseMeta": {"status": 200, "success": True}}


def _tree(name):
    return copy.deepcopy(FIXTURES[name])


def _app(positioning):
    app = {"id": "a1", "name": "zz-app", "slug": "zz-app"}
    if positioning:
        app["applicationDetail"] = {"appPositioning": {"type": positioning}}
    return app


def _seed(widgets, positioning="ANVIL", **extra):
    seed = {
        "widgets": widgets,
        "ui": {"applications": {"currentApplication": _app(positioning)}},
        "defaults": {t: (s.get("defaults") or {}) for t, s in server.WIDGET_PROPS.items()
                     if t.startswith("WDS_") or t in ("ZONE_WIDGET", "SECTION_WIDGET")},
        "serveLiveDsl": True,
    }
    seed.update(extra)
    return seed


def _dispatched(client, action_type=None):
    out = [a for c in client.calls for a in c["dispatched"]]
    return [a for a in out if action_type is None or a["type"] == action_type]


def _fetches(client, method, part):
    return [f for c in client.calls for f in c["fetches"] if f["method"] == method and part in f["url"]]


class _Base(unittest.TestCase):
    def setUp(self):
        self._client = server.client
        for name, value in (("ensure_ready", AsyncMock()), ("ANVIL_SAVE_IDLE_MS", 50),
                            ("ANVIL_CONFIRM_MS", 600), ("LAYOUT_LOAD_WAIT_MS", 400)):
            patcher = patch.object(server, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def tearDown(self):
        server.client = self._client

    def _use(self, seed):
        server.client = FakeClient(seed)
        return server.client


class CustomWidgetTests(_Base):
    def test_anvil_custom_widget_is_wds(self):
        client = self._use(_seed(_tree("one_section_two_zones")))
        out = asyncio.run(server.create_custom_widget(
            html="<div class='app'>{{ not a binding }}</div>", css=".app{color:red}", js="appsmith.onReady(()=>{})",
            default_model={"rows": 3}, name="cwHero", parent_id="Z2"))
        adds = _dispatched(client, "ANVIL_ADD_NEW_WIDGET")
        self.assertEqual(len(adds), 1)
        self.assertEqual(adds[0]["payload"]["newWidget"]["type"], "WDS_CUSTOM_WIDGET")
        self.assertEqual(adds[0]["payload"]["highlight"]["canvasId"], "Z2")
        self.assertEqual(_dispatched(client, "WIDGET_ADD_CHILD"), [])
        self.assertEqual(_fetches(client, "PUT", "/api/v1/layouts/"), [])
        self.assertEqual(out["type"], "WDS_CUSTOM_WIDGET")
        self.assertEqual(out["widgetName"], "cwHero")
        self.assertEqual(out["effectiveParentId"], "Z2")
        self.assertTrue(out["persisted"])
        self.assertTrue(out["synced"])
        w = client.last["widgets"][out["widgetId"]]
        # Same source handling as the fixed layout: formatted, written to both fields as is.
        src = w["srcDoc"]
        self.assertEqual(w["uncompiledSrcDoc"], src)
        self.assertIn("{{ not a binding }}", src["html"])
        self.assertIn("color: red", src["css"])
        self.assertEqual(json.loads(w["defaultModel"]), {"rows": 3})
        bound = [p["key"] for p in w.get("dynamicBindingPathList") or []]
        self.assertFalse([k for k in bound if k.startswith(("srcDoc", "uncompiledSrcDoc"))])
        # No fixed-layout frame props on a WDS widget.
        self.assertNotIn("borderWidth", w)

    def test_anvil_custom_widget_starter_source_and_after(self):
        client = self._use(_seed(_tree("one_section_two_zones")))
        out = asyncio.run(server.create_custom_widget(after="Button1"))
        self.assertTrue(out["persisted"])
        self.assertFalse(out["synced"])
        self.assertEqual(out["effectiveParentId"], "Z1")
        w = client.last["widgets"][out["widgetId"]]
        self.assertEqual(w["type"], "WDS_CUSTOM_WIDGET")
        # Unseeded: the widget keeps the editor's starter source, nothing is written over it.
        self.assertEqual(w["srcDoc"], server.WIDGET_PROPS["WDS_CUSTOM_WIDGET"]["defaults"]["srcDoc"])
        written = [k for a in _dispatched(client, "BATCH_UPDATE_WIDGET_PROPERTY")
                   for k in a["payload"]["updates"]["modify"]]
        self.assertNotIn("srcDoc", written)

    def test_anvil_custom_widget_error_is_not_synced(self):
        # A failed add (here: no such parent) must not claim the source was written.
        self._use(_seed(_tree("one_section_two_zones")))
        out = asyncio.run(server.create_custom_widget(html="<p/>", parent_id="NoSuchZone"))
        self.assertIn("error", out)
        self.assertFalse(out["synced"])

    def test_anvil_custom_widget_refuses_grid_args(self):
        for args in ({"left": 0}, {"top": 2}, {"columns": 12}, {"rows": 20}):
            with self.subTest(args=args):
                client = self._use(_seed(_tree("one_section_two_zones")))
                with self.assertRaises(ValueError) as ctx:
                    asyncio.run(server.create_custom_widget(html="<p/>", **args))
                self.assertIn("no grid position", str(ctx.exception))
                self.assertIn("parent_id/after/before", str(ctx.exception))
                self.assertEqual(_dispatched(client), [])

    def test_fixed_custom_widget_unchanged(self):
        client = self._use(_seed({"0": root_widget()}, positioning=None, dom=[]))
        asyncio.run(server.create_custom_widget(html="<p/>", name="cw1"))
        adds = _dispatched(client, "WIDGET_ADD_CHILD")
        self.assertEqual([a["payload"]["type"] for a in adds], ["CUSTOM_WIDGET"])
        self.assertEqual(_dispatched(client, "ANVIL_ADD_NEW_WIDGET"), [])


class ClearCanvasTests(_Base):
    def test_anvil_clear_canvas_deletes_sections(self):
        client = self._use(_seed(_tree("one_section_two_zones")))
        out = asyncio.run(server.clear_canvas())
        deletes = _dispatched(client, "WIDGET_SINGLE_DELETE")
        self.assertEqual([d["payload"]["widgetId"] for d in deletes], ["S", "M"])
        self.assertTrue(all(d["payload"]["disallowUndo"] for d in deletes))
        # The editor's own delete saga saves; no bulk delete, no layout PUT of our own.
        self.assertEqual(_dispatched(client, "WIDGET_DELETE"), [])
        self.assertEqual(_fetches(client, "PUT", "/api/v1/layouts/"), [])
        self.assertEqual(out, {"deleted": 2, "persisted": True})
        widgets = client.last["widgets"]
        self.assertEqual(list(widgets), ["0"])
        self.assertEqual(widgets["0"]["children"], [])
        self.assertEqual(widgets["0"]["layout"][0]["layout"], [])

    def test_anvil_clear_canvas_empty_page(self):
        client = self._use(_seed(_tree("empty_page")))
        self.assertEqual(asyncio.run(server.clear_canvas()), {"deleted": 0, "persisted": True})
        self.assertEqual(_dispatched(client), [])

    def test_anvil_clear_canvas_reports_a_widget_left_behind(self):
        with patch.object(server, "ANVIL_DELETE_STEP_MS", 200):
            self._use(_seed(_tree("one_section_two_zones"), undeletable=["M"]))
            out = asyncio.run(server.clear_canvas())
        self.assertFalse(out["persisted"])
        self.assertEqual(out["deleted"], 1)
        self.assertIn("Modal1", out["error"])

    def test_fixed_clear_canvas_unchanged(self):
        seed = _seed({"0": root_widget(["w1"]), "w1": {
            "widgetId": "w1", "widgetName": "Btn", "type": "BUTTON_WIDGET", "parentId": "0",
            "dynamicBindingPathList": [], "dynamicTriggerPathList": []}}, positioning=None)
        client = self._use(seed)
        asyncio.run(server.clear_canvas())
        self.assertEqual([d["payload"]["widgetId"] for d in _dispatched(client, "WIDGET_DELETE")], ["w1"])
        self.assertEqual(_dispatched(client, "WIDGET_SINGLE_DELETE"), [])


def _page_meta():
    return [{"match": "/api/v1/pages/p1", "method": "GET",
             "body": {**OK, "data": {"name": "Page1", "layouts": [{"id": "l1", "dsl": {"widgetId": "0", "children": []}}]}}}]


class ExportImportTests(_Base):
    def test_export_reports_layout(self):
        self._use(_seed(_tree("one_section_two_zones")))
        full = asyncio.run(server.export_page())
        self.assertEqual(full["layoutSystem"], "ANVIL")
        self.assertIn("dsl", full)
        summary = asyncio.run(server.export_page(summary=True))
        self.assertEqual(summary["layoutSystem"], "ANVIL")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "page.json"
            meta = asyncio.run(server.export_page(save_to_path=str(path)))
            self.assertEqual(meta["layoutSystem"], "ANVIL")
            self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["layoutSystem"], "ANVIL")

    def test_export_reports_fixed(self):
        self._use(_seed({"0": root_widget()}, positioning=None))
        self.assertEqual(asyncio.run(server.export_page())["layoutSystem"], "FIXED")

    def test_import_refuses_mixed_layout(self):
        anvil_dsl = {"widgetId": "0", "children": [], "layout": []}
        cases = [
            # (target layout, import kwargs builder, source label in the message)
            ("ANVIL", lambda tmp: {"dsl": anvil_dsl}, "FIXED"),  # a bare DSL carries no layout: FIXED
            ("ANVIL", lambda tmp: {"from_path": _write(tmp, {"layoutSystem": "FIXED", "dsl": anvil_dsl})}, "FIXED"),
            ("ANVIL", lambda tmp: {"from_path": _write(tmp, {"dsl": anvil_dsl})}, "FIXED"),
            (None, lambda tmp: {"from_path": _write(tmp, {"layoutSystem": "ANVIL", "dsl": anvil_dsl})}, "ANVIL"),
            (None, lambda tmp: {"dsl": {"layoutSystem": "ANVIL", "dsl": anvil_dsl}}, "ANVIL"),
        ]
        for target, kwargs, source in cases:
            with self.subTest(target=target, source=source), tempfile.TemporaryDirectory() as tmp:
                client = self._use(_seed(_tree("empty_page"), positioning=target, serveLiveDsl=False,
                                         responses=_page_meta()))
                with self.assertRaises(ValueError) as ctx:
                    asyncio.run(server.import_page(**kwargs(tmp)))
                msg = str(ctx.exception)
                self.assertIn(f"source layout {source}", msg)
                self.assertIn(f"this page's layout {target or 'FIXED'}", msg)
                self.assertEqual(_fetches(client, "PUT", "/api/v1/layouts/"), [])

    def test_import_same_layout_writes(self):
        anvil_dsl = {"widgetId": "0", "children": [], "layout": []}
        with tempfile.TemporaryDirectory() as tmp:
            for kwargs in ({"from_path": _write(tmp, {"layoutSystem": "ANVIL", "dsl": anvil_dsl})},
                           {"dsl": {"layoutSystem": "ANVIL", "pageId": "p0", "dsl": anvil_dsl}}):
                with self.subTest(kwargs=list(kwargs)):
                    client = self._use(_seed(_tree("empty_page"), serveLiveDsl=False, responses=_page_meta()))
                    out = asyncio.run(server.import_page(**kwargs))
                    self.assertTrue(out["restored"])
                    puts = _fetches(client, "PUT", "/api/v1/layouts/l1/pages/p1")
                    self.assertEqual(puts[0]["body"], {"dsl": anvil_dsl})

    def test_fixed_import_of_bare_dsl_unchanged(self):
        client = self._use(_seed({"0": root_widget()}, positioning=None, serveLiveDsl=False,
                                 responses=_page_meta()))
        out = asyncio.run(server.import_page(dsl={"widgetId": "0", "children": []}))
        self.assertTrue(out["restored"])
        self.assertEqual(len(_fetches(client, "PUT", "/api/v1/layouts/")), 1)

    def _overwritten_seed(self, verify_bodies):
        meta = {**OK, "data": {"name": "Page1", "layouts": [{"id": "l1", "dsl": {"widgetId": "0", "children": []}}]}}
        bodies = [meta] + [{**OK, "data": {"layouts": [{"id": "l1", "dsl": d}]}} for d in verify_bodies]
        return _seed({"0": root_widget()}, positioning=None, serveLiveDsl=False,
                     responses=[{"match": "/api/v1/pages/p1", "method": "GET", "bodies": bodies}])

    DSL = {"widgetId": "0", "children": [{"widgetId": "a", "children": []}, {"widgetId": "cw", "children": []}]}
    STALE = {"widgetId": "0", "children": [{"widgetId": "a", "children": []}]}

    def test_import_rewrites_once_when_a_pending_editor_save_overwrote_it(self):
        # Seen live (2026-12-10): an import right after delete_widgets reported restored, but the
        # editor's pending save landed after it and the server kept the old tree.
        client = self._use(self._overwritten_seed([self.STALE, self.DSL]))
        out = asyncio.run(server.import_page(dsl=self.DSL))
        self.assertTrue(out["restored"])
        self.assertTrue(out["verified"])
        self.assertEqual(out["rewrites"], 1)
        self.assertEqual(len(_fetches(client, "PUT", "/api/v1/layouts/")), 2)

    def test_import_that_never_sticks_is_an_error(self):
        client = self._use(self._overwritten_seed([self.STALE, self.STALE]))
        out = asyncio.run(server.import_page(dsl=self.DSL))
        self.assertFalse(out.get("verified"))
        self.assertIn("overwritten", out["error"])
        self.assertEqual(len(_fetches(client, "PUT", "/api/v1/layouts/")), 2)


def _write(tmp, data):
    path = Path(tmp) / f"export{len(list(Path(tmp).iterdir()))}.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return str(path)


CONSUMABLES = {**OK, "data": {"packages": [{"id": "pp1", "name": "Pkg"}], "modules": [
    {"id": "pub_q", "originModuleId": "mq", "name": "q_list", "type": "QUERY_MODULE", "moduleUUID": "uq", "packageId": "pp1"},
    {"id": "pub_j", "originModuleId": "mj", "name": "js_util", "type": "JS_MODULE", "moduleUUID": "uj", "packageId": "pp1"},
    {"id": "pub_u", "originModuleId": "mu", "name": "header_ui", "type": "UI_MODULE", "moduleUUID": "uu", "packageId": "pp1"},
]}}


def _module_seed(positioning="ANVIL"):
    return _seed(_tree("empty_page"), positioning=positioning, serveLiveDsl=False, responses=[
        {"match": "/api/v1/packages/consumables", "body": CONSUMABLES},
        {"match": "/api/v1/moduleInstances?contextId=p1", "method": "GET", "body": {**OK, "data": [
            {"id": "inst2", "name": "hdr", "type": "UI_MODULE", "moduleUUID": "uu", "sourceModuleId": "pub_u", "inputs": {}}]}},
        {"match": "/api/v1/moduleInstances", "method": "POST",
         "body": {**OK, "data": {"moduleInstance": {"id": "inst9", "name": "q1", "type": "QUERY_MODULE", "inputs": {}}}}},
    ])


class PreviewHiddenTests(_Base):
    def test_wds_modal_is_opened_captured_and_closed(self):
        # SHOW_MODAL / CLOSE_MODAL open and close a WDS modal too (verified live 2026-12-10).
        client = self._use(_seed(_tree("one_section_two_zones"), dom=[]))
        modal = next(w for w in client.seed["widgets"].values() if w.get("type") == "WDS_MODAL_WIDGET")

        async def shot(**_):
            return "aGVsbG8="  # base64 "hello"
        client.capture_screenshot = shot
        image = asyncio.run(server.preview_hidden(modal["widgetName"]))
        self.assertEqual(image.data, b"hello")
        types = [a["type"] for a in _dispatched(client)]
        self.assertEqual([t for t in types if t in ("SHOW_MODAL", "CLOSE_MODAL")], ["SHOW_MODAL", "CLOSE_MODAL"])


class PreviewHiddenWindowTests(_Base):
    def _modal_client(self, opacity, visibility):
        tree = _tree("one_section_two_zones")
        client = self._use(_seed(tree, visibility=visibility, dom=[]))
        modal = next(w for w in client.seed["widgets"].values() if w.get("type") == "WDS_MODAL_WIDGET")
        client.seed["dom"] = [{"match": [f'[id^="layout_{modal["widgetId"]}_"]'], "opacity": opacity,
                               "width": 400, "height": 300}]
        shots = []

        async def shot(**_):
            shots.append(1)
            return "aGVsbG8="
        client.capture_screenshot = shot
        return client, modal, shots

    def test_modal_left_transparent_in_a_hidden_window_fails_loudly(self):
        # Seen live (2026-12-10): with the Firefox window minimized the browser runs no animation
        # frame, so the WDS modal's fade-in never starts and the capture showed the page alone.
        client, modal, shots = self._modal_client(opacity=0, visibility="hidden")
        with self.assertRaises(RuntimeError) as ctx:
            asyncio.run(server.preview_hidden(modal["widgetName"]))
        self.assertIn("minimized", str(ctx.exception))
        self.assertEqual(shots, [])
        types = [a["type"] for a in _dispatched(client)]
        self.assertEqual(types.count("CLOSE_MODAL"), 1)

    def test_visible_modal_is_captured(self):
        client, modal, shots = self._modal_client(opacity=1, visibility="visible")
        asyncio.run(server.preview_hidden(modal["widgetName"]))
        self.assertEqual(shots, [1])


class ScreenshotTests(_Base):
    def test_widget_crop_finds_an_anvil_widget_by_name(self):
        # On an Anvil page a widget's DOM node is #anvil_widget_<id> (no .appsmith_widget_<id>).
        tree = _tree("one_section_two_zones")
        button = tree["B"]
        client = self._use(_seed(tree, dom=[{"match": [f"#anvil_widget_{button['widgetId']}"],
                                             "x": 100, "y": 50, "width": 120, "height": 40}]))
        seen = {}

        async def shot(clip=None, origin=None):
            seen["clip"] = clip
            return "aGVsbG8="
        client.capture_screenshot = shot
        asyncio.run(server.capture_screenshot(widget_id=button["widgetName"]))
        self.assertEqual(seen["clip"], {"type": "box", "x": 92, "y": 42, "width": 136, "height": 56})


class ModuleInstanceTests(_Base):
    def test_anvil_query_and_js_module_instances_are_added(self):
        client = self._use(_module_seed())
        out = asyncio.run(server.add_module_instances([{"module": "q_list", "name": "q1"},
                                                       {"module": "js_util", "name": "j1"}]))
        self.assertEqual([r.get("error") for r in out], [None, None])
        posts = _fetches(client, "POST", "/api/v1/moduleInstances")
        self.assertEqual([p["body"]["sourceModuleId"] for p in posts], ["pub_q", "pub_j"])

    def test_anvil_ui_module_instances_are_refused(self):
        # Finding (f): a UI-module drop on an Anvil page is not verified, so it stays refused,
        # and a batch with one is refused as a whole: nothing is created.
        for batch in ([{"module": "header_ui", "name": "hdr"}],
                      [{"module": "q_list", "name": "q1"}, {"module": "uu", "name": "hdr"}]):
            with self.subTest(batch=[b["module"] for b in batch]):
                client = self._use(_module_seed())
                with self.assertRaises(ValueError) as ctx:
                    asyncio.run(server.add_module_instances(batch))
                msg = str(ctx.exception)
                self.assertIn("The responsive editor does not support module instances.", msg)
                self.assertIn("hdr", msg)
                self.assertEqual(_fetches(client, "POST", "/api/v1/moduleInstances"), [])
                self.assertEqual(_dispatched(client), [])

    def test_fixed_ui_module_instance_unchanged(self):
        client = self._use(_module_seed(positioning=None))
        asyncio.run(server.add_module_instances([{"module": "header_ui", "name": "hdr"}]))
        adds = _dispatched(client, "WIDGET_ADD_CHILD")
        self.assertEqual([a["payload"]["type"] for a in adds], ["MODULE_WIDGET_uu"])


if __name__ == "__main__":
    unittest.main()
