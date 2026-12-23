"""Tools that go through an Appsmith editor saga must survive how that saga behaves (debounced,
takeLatest, takeLeading) and must report what really landed. The fake store emulates each one
(tests/snippet_harness.py)."""

import asyncio
import unittest
import unittest.mock

from appsmith_mcp import server
from tests.snippet_harness import FakeClient, find_node, root_widget

BODY_A = "export default {\n  a () { return 1 }\n}"
BODY_B = "export default {\n  b () { return 1 }\n}"


def widget(wid, name, wtype="TEXT_WIDGET", parent="0", **extra):
    return {"widgetId": wid, "widgetName": name, "type": wtype, "parentId": parent, "children": [],
            "leftColumn": 0, "rightColumn": 10, "topRow": 0, "bottomRow": 4,
            "dynamicBindingPathList": [], "dynamicTriggerPathList": [], **extra}


def js(oid, name, body, page="p1", functions=()):
    return {"config": {"id": oid, "name": name, "pageId": page, "body": body,
                       "actions": [{"id": f"{oid}_{f}", "name": f} for f in functions]}}


class SagaCase(unittest.TestCase):
    def use(self, **seed):
        seed.setdefault("widgets", {"0": root_widget()})
        self.client = FakeClient(seed)
        server.client, server.ready = self.client, True

    def run_tool(self, coro):
        return asyncio.run(coro)

    def dispatched(self, kind):
        return [d["payload"] for c in self.client.calls for d in c["dispatched"] if d["type"] == kind]


class JsObjectTests(SagaCase):
    def two_objects(self, **extra):
        self.use(jsActions=[js("j1", "UmJS", BODY_A, functions=["a"]), js("j2", "DoisJS", BODY_B, functions=["b"])], **extra)

    def test_patching_two_objects_saves_both(self):
        self.two_objects()
        out = self.run_tool(server.patch_js_objects([
            {"target_id": "j1", "old": "return 1", "new": "return 2"},
            {"target_id": "j2", "old": "return 1", "new": "return 3"}]))
        self.assertEqual([r.get("persisted") for r in out], [True, True], out)
        self.assertIn("return 2", self.client.last["jsSaved"]["j1"])
        self.assertIn("return 3", self.client.last["jsSaved"]["j2"])

    def test_two_edits_of_the_same_object_are_both_kept(self):
        self.use(jsActions=[js("j1", "UmJS", "export default {\n  a () { return 1 },\n  b () { return 5 }\n}")])
        out = self.run_tool(server.patch_js_objects([
            {"target_id": "j1", "old": "return 1", "new": "return 2"},
            {"target_id": "j1", "old": "return 5", "new": "return 6"}]))
        self.assertEqual([r.get("replacements") for r in out], [1, 1])
        saved = self.client.last["jsSaved"]["j1"]
        self.assertIn("return 2", saved)
        self.assertIn("return 6", saved)

    def test_updating_two_objects_saves_both(self):
        self.two_objects()
        out = self.run_tool(server.update_js_objects([
            {"js_object_id": "j1", "body": BODY_A.replace("1", "7")},
            {"js_object_id": "j2", "body": BODY_B.replace("1", "8")}]))
        self.assertEqual([r.get("persisted") for r in out], [True, True], out)
        self.assertIn("return 7", self.client.last["jsSaved"]["j1"])
        self.assertIn("return 8", self.client.last["jsSaved"]["j2"])

    def test_same_functions_still_waits_for_the_save(self):
        # The store shows the new body at once; only the server's copy says it was saved.
        self.two_objects()
        out = self.run_tool(server.update_js_objects([{"js_object_id": "j1", "body": BODY_A.replace("1", "7")}]))
        self.assertTrue(out[0]["persisted"])
        self.assertIn("return 7", self.client.last["jsSaved"]["j1"])

    def test_a_save_that_fails_is_reported(self):
        self.two_objects(jsSaveFails=["j1"])
        with unittest.mock.patch.object(server, "JS_SAVE_WAIT_MS", 600):
            out = self.run_tool(server.patch_js_objects([{"target_id": "j1", "old": "return 1", "new": "return 2"}]))
        self.assertFalse(out[0].get("persisted"))
        self.assertIn("error", out[0])

    def test_object_of_another_page_is_refused(self):
        self.use(jsActions=[js("j1", "UmJS", BODY_A, page="p2")])
        for out in (self.run_tool(server.patch_js_objects([{"target_id": "j1", "old": "return 1", "new": "return 2"}])),
                    self.run_tool(server.update_js_objects([{"js_object_id": "j1", "body": BODY_B}]))):
            self.assertIn("switch_page", out[0]["error"])
        self.assertEqual(self.dispatched("UPDATE_JS_ACTION_BODY_INIT"), [])

    def test_patch_matches_a_body_saved_with_crlf(self):
        self.use(jsActions=[js("j1", "UmJS", BODY_A.replace("\n", "\r\n"))])
        out = self.run_tool(server.patch_js_objects([
            {"target_id": "j1", "old": "{\n  a () { return 1 }", "new": "{\n  a () { return 2 }"}]))
        self.assertTrue(out[0].get("persisted"), out)
        self.assertIn("return 2", self.client.last["jsSaved"]["j1"])

    def test_missing_body_or_unknown_key_is_refused(self):
        self.two_objects()
        for bad in ({"js_object_id": "j1"}, {"js_object_id": "j1", "from_path": "x.js"},
                    {"js_object_id": "j1", "body": "   "}, {"js_object_id": "j1", "body": BODY_A, "from_path": "x.js"}):
            with self.assertRaisesRegex(ValueError, "body|from_path"):
                self.run_tool(server.update_js_objects([bad]))
        with self.assertRaisesRegex(ValueError, "body"):
            self.run_tool(server.create_js_objects([{"name": "NovoJS"}]))
        self.assertEqual(self.client.calls, [])


class TabTests(SagaCase):
    def tabs(self):
        tabs = widget("t", "tabs", "TABS_WIDGET", children=["c1", "c2", "c3"], tabsObj={
            f"tab{i}": {"id": f"tab{i}", "index": i - 1, "label": f"Aba {i}", "widgetId": f"c{i}", "isVisible": True}
            for i in (1, 2, 3)})
        self.use(widgets={"0": root_widget(["t"]), "t": tabs,
                          **{f"c{i}": widget(f"c{i}", f"Canvas{i}", "CANVAS_WIDGET", "t") for i in (1, 2, 3)}})

    def test_remove_deletes_the_tabs_and_their_canvas(self):
        self.tabs()
        out = self.run_tool(server.manage_tabs("t", remove=["tab1", "tab3"]))
        self.assertEqual(out["removed"], ["tab1", "tab3"])
        self.assertEqual([t["id"] for t in out["tabs"]], ["tab2"])
        saved = find_node(self.client.persisted_dsl(), "t")
        self.assertEqual(list(saved["tabsObj"]), ["tab2"])
        self.assertEqual([c["widgetId"] for c in saved["children"]], ["c2"])

    def test_what_was_not_removed_is_an_error(self):
        self.tabs()
        out = self.run_tool(server.manage_tabs("t", remove=["nope", "tab1", "tab2", "tab3"]))
        self.assertEqual(out["removed"], ["tab1", "tab2"])
        self.assertIn("nope", out["error"])
        self.assertIn("last tab", out["error"])

    def test_removing_the_default_tab_picks_another_one(self):
        self.tabs()
        self.client.seed["widgets"]["t"]["defaultTab"] = "Aba 1"
        out = self.run_tool(server.manage_tabs("t", remove=["tab1"]))
        self.assertEqual(out["defaultTab"], "Aba 2")
        self.assertEqual(find_node(self.client.persisted_dsl(), "t")["defaultTab"], "Aba 2")
        out = self.run_tool(server.manage_tabs("t", remove=["tab3"]))
        self.assertNotIn("defaultTab", out)

    def test_a_child_goes_to_the_first_tab_as_shown(self):
        self.tabs()
        self.client.seed["widgets"]["b"] = widget("b", "btn", "BUTTON_WIDGET")
        self.client.seed["widgets"]["0"]["children"].append("b")
        self.run_tool(server.manage_tabs("t", reorder=["tab3", "tab1", "tab2"]))
        out = self.run_tool(server.reparent_widgets([{"widget_id": "b", "new_parent_id": "t"}]))
        self.assertEqual(out[0]["newParent"], "c3")

    def test_add_with_label(self):
        self.tabs()
        out = self.run_tool(server.manage_tabs("t", add=[{"label": "Nova"}]))
        self.assertEqual(out["tabs"][-1]["label"], "Nova")
        self.assertTrue(out["persisted"])


class RenameTests(SagaCase):
    def test_batch_rename_applies_every_entry(self):
        self.use(widgets={"0": root_widget(["a", "b"]), "a": widget("a", "Text1"), "b": widget("b", "Text2")})
        out = self.run_tool(server.rename_widgets([{"widget_id": "a", "new_name": "txt_a"}, {"widget_id": "b", "new_name": "txt_b"}]))
        self.assertEqual([r.get("persisted") for r in out], [True, True], out)
        self.assertEqual(find_node(self.client.persisted_dsl(), "a")["widgetName"], "txt_a")

    def test_duplicated_name_renames_only_the_widget_asked_for(self):
        self.use(widgets={"0": root_widget(["a", "b"]), "a": widget("a", "Text1"), "b": widget("b", "Text1")})
        out = self.run_tool(server.rename_widgets([{"widget_id": "a", "new_name": "txt_a"}]))
        self.assertTrue(out[0].get("persisted"), out)
        self.assertIn("b", out[0]["warning"])
        dsl = self.client.persisted_dsl()
        self.assertEqual((find_node(dsl, "a")["widgetName"], find_node(dsl, "b")["widgetName"]), ("txt_a", "Text1"))

    def test_name_in_use_is_refused_before_anything_is_written(self):
        self.use(widgets={"0": root_widget(["a", "b"]), "a": widget("a", "Text1"), "b": widget("b", "txt_b")},
                 actions=[{"config": {"id": "q1", "name": "q_lista", "pageId": "p1"}}])
        out = self.run_tool(server.rename_widgets([{"widget_id": "a", "new_name": "txt_b"}, {"widget_id": "a", "new_name": "q_lista"}]))
        for r in out:
            self.assertIn("already used", r["error"])
        self.assertIsNone(self.client.persisted_dsl())


class PageAndDeleteTests(SagaCase):
    def test_creating_several_pages_creates_them_all(self):
        self.use()
        out = self.run_tool(server.create_pages(["Um", "Dois", "Três"]))
        self.assertEqual(self.client.last["pages"], ["Page1", "Um", "Dois", "Três"])
        self.assertTrue(all(r["pageId"] and "error" not in r for r in out), out)

    def test_page_name_over_the_limit_is_refused(self):
        self.use()
        with self.assertRaisesRegex(ValueError, "30"):
            self.run_tool(server.create_pages(["x" * 31]))
        self.assertEqual(self.client.calls, [])

    def test_page_that_was_not_created_is_an_error(self):
        self.use(rejectPages=["Um"])
        with unittest.mock.patch.object(server, "SAGA_WAIT_MS", 400):
            out = self.run_tool(server.create_pages(["Um"]))
        self.assertIsNone(out[0]["pageId"])
        self.assertIn("error", out[0])

    def test_deletes_report_what_really_went(self):
        self.use(actions=[{"config": {"id": "q1", "name": "q1"}}, {"config": {"id": "q2", "name": "q2"}}],
                 jsActions=[js("j1", "UmJS", BODY_A), js("j2", "DoisJS", BODY_B)], datasources=[{"id": "d1", "name": "d1"}],
                 pageList={"currentPageId": "p1", "applicationId": "a1", "pages": [
                     {"pageId": f"p{i}", "basePageId": f"p{i}", "pageName": f"P{i}"} for i in (1, 2, 3)]},
                 undeletable=["q2", "d1"])
        with unittest.mock.patch.object(server, "SAGA_WAIT_MS", 400):
            queries = self.run_tool(server.delete_queries(["q1", "q2", "nope"]))
            sources = self.run_tool(server.delete_datasources(["d1"]))
            pages = self.run_tool(server.delete_pages(["p2", "p3"]))
            objects = self.run_tool(server.delete_js_objects(["j1", "j2"]))
        self.assertEqual([bool(r.get("deleted")) for r in queries], [True, False, False])
        self.assertTrue(all("error" in r for r in queries[1:] + sources), (queries, sources))
        self.assertEqual([r.get("deleted") for r in pages], [True, True], pages)
        self.assertEqual([r.get("deleted") for r in objects], [True, True], objects)

    def test_a_js_object_created_in_another_page_says_the_editor_moved(self):
        self.use(plugins=[{"id": "js", "type": "JS"}], pageList={"currentPageId": "p1", "applicationId": "a1", "pages": [
            {"pageId": f"p{i}", "basePageId": f"p{i}", "pageName": f"P{i}"} for i in (1, 2)]})
        same = self.run_tool(server.create_js_objects([{"name": "UmJS", "body": BODY_A}]))
        self.assertTrue(same[0]["id"])
        self.assertNotIn("warning", same[0])
        other = self.run_tool(server.create_js_objects([{"name": "UmJS", "body": BODY_A, "page_id": "p2"}]))
        self.assertTrue(other[0]["id"])
        self.assertIn("switch_page(p1)", other[0]["warning"])


if __name__ == "__main__":
    unittest.main()
