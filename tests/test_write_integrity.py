"""Writes must land exactly as asked, never lose what was already saved, never hand a secret to
the model, and never report a success that was not confirmed."""

import asyncio
import json
import unittest
import unittest.mock

from appsmith_mcp import server
from tests.snippet_harness import FakeClient, find_node, keys, root_widget
from tests.test_editor_sagas import SagaCase, widget

SECRET = "segredo-literal"


def table(**extra):
    col = {"id": "nome", "originalId": "nome", "alias": "nome", "columnType": "text", "isVisible": True,
           "computedValue": "{{tb.processedTableData.map((currentRow) => (currentRow.nome))}}", "index": 0}
    return widget("tb", "tb", "TABLE_WIDGET_V2", tableData="{{q.data}}", primaryColumns={"nome": col},
                  columnOrder=["nome"], derivedColumns={}, columnWidthMap={"nome": 90},
                  dynamicBindingPathList=[{"key": "tableData"}, {"key": "primaryColumns.nome.computedValue"}], **extra)


class LayoutTests(SagaCase):
    def test_dotted_props_reach_the_dsl_as_nested_values_only(self):
        self.use(widgets={"0": root_widget(["tb"]), "tb": table()})
        out = self.run_tool(server.update_widgets([{"widget_id": "tb", "props": {
            "primaryColumns.nome.label": "Nome", "primaryColumns.nome.onSubmit": "{{q_salvar.run()}}"}}]))
        self.assertTrue(out[0]["persisted"], out)
        saved = find_node(self.client.persisted_dsl(), "tb")
        self.assertEqual([k for k in saved if "." in k], [])
        self.assertEqual(saved["primaryColumns"]["nome"]["label"], "Nome")
        self.assertEqual(keys(saved["dynamicTriggerPathList"]), ["primaryColumns.nome.onSubmit"])
        self.assertEqual(keys(saved["dynamicBindingPathList"]), ["primaryColumns.nome.computedValue", "tableData"])

    def test_a_binding_replaced_by_a_literal_is_unregistered(self):
        self.use(widgets={"0": root_widget(["tb"]), "tb": table()})
        self.run_tool(server.update_widgets([{"widget_id": "tb", "props": {"primaryColumns.nome.computedValue": "x"}}]))
        self.assertEqual(keys(find_node(self.client.persisted_dsl(), "tb")["dynamicBindingPathList"]), ["tableData"])

    def test_dotted_write_to_a_column_that_does_not_exist_is_refused(self):
        self.use(widgets={"0": root_widget(["tb"]), "tb": table()})
        with self.assertRaisesRegex(ValueError, "no column 'cidade'"):
            self.run_tool(server.update_widgets([{"widget_id": "tb", "props": {"primaryColumns.cidade.label": "Cidade"}}]))
        self.assertIsNone(self.client.persisted_dsl())

    def test_an_unloaded_canvas_never_overwrites_a_full_page(self):
        saved = {"widgetId": "0", "children": [{"widgetId": f"w{i}", "children": []} for i in range(20)]}
        self.use(widgets={"0": root_widget(["a"]), "a": widget("a", "txt_a")},
                 responses=[{"match": "/api/v1/pages/p1", "body": {"responseMeta": {"success": True},
                                                                  "data": {"layouts": [{"dsl": saved}]}}}])
        out = self.run_tool(server.update_widgets([{"widget_id": "a", "props": {"text": "Oi"}}]))
        self.assertIn("20", out[0]["error"])
        self.assertIsNone(self.client.persisted_dsl())

    def test_clearing_a_full_page_is_still_allowed(self):
        ids = [f"w{i}" for i in range(20)]
        saved = {"widgetId": "0", "children": [{"widgetId": i, "children": []} for i in ids]}
        self.use(widgets={"0": root_widget(ids), **{i: widget(i, i) for i in ids}},
                 responses=[{"match": "/api/v1/pages/p1", "body": {"responseMeta": {"success": True},
                                                                  "data": {"layouts": [{"dsl": saved}]}}}])
        self.assertTrue(self.run_tool(server.clear_canvas())["persisted"])


class TableTests(SagaCase):
    def test_configured_width_wins_over_a_column_dragged_in_the_editor(self):
        self.use(widgets={"0": root_widget(["tb"]), "tb": table()})
        self.run_tool(server.manage_table_columns("tb", configure=[{"id": "nome", "width": 220}]))
        saved = find_node(self.client.persisted_dsl(), "tb")
        self.assertEqual((saved["primaryColumns"]["nome"]["width"], saved["columnWidthMap"]["nome"]), (220, 220))

    def test_add_and_configure_take_edit_and_event_props(self):
        self.use(widgets={"0": root_widget(["tb"]), "tb": table()})
        out = self.run_tool(server.manage_table_columns(
            "tb", add=[{"id": "status", "columnType": "select", "editable": True, "onOptionChange": "{{q_salvar.run()}}",
                        "selectOptions": "{{ [{label: 'A', value: 'a'}] }}", "inventada": 1}],
            configure=[{"id": "nome", "onSubmit": "{{q_salvar.run()}}"}]))
        saved = find_node(self.client.persisted_dsl(), "tb")
        status = saved["primaryColumns"]["status"]
        self.assertTrue(status["isEditable"] and status["isCellEditable"])
        self.assertEqual(status["onOptionChange"], "{{q_salvar.run()}}")
        self.assertIn("selectOptions", status)
        self.assertEqual(keys(saved["dynamicTriggerPathList"]),
                         ["primaryColumns.nome.onSubmit", "primaryColumns.status.onOptionChange"])
        self.assertIn("inventada", json.dumps(out["ignored"]))

    def test_columns_survive_a_later_write_when_the_store_is_frozen(self):
        self.use(widgets={"0": root_widget(["tb"]), "tb": table()}, frozen=True)
        out = self.run_tool(server.manage_table_columns("tb", add=[{"id": "extra"}]))
        self.assertTrue(out["persisted"], out)
        self.run_tool(server.update_widgets([{"widget_id": "tb", "props": {"isVisible": False}}]))
        self.assertIn("extra", find_node(self.client.persisted_dsl(), "tb")["primaryColumns"])

    def test_connecting_data_works_when_the_store_is_frozen(self):
        self.use(widgets={"0": root_widget(["tb"]), "tb": table()}, frozen=True,
                 actions=[{"config": {"id": "q1", "name": "q_lista", "pageId": "p1"}, "data": {"body": [{"cidade": "BH"}]}}])
        out = self.run_tool(server.connect_widget_data("tb", "q_lista"))
        self.assertTrue(out.get("persisted"), out)
        self.assertEqual(self.client.last["widgets"]["tb"]["tableData"], "{{q_lista.data}}")


class SamePageNameTests(SagaCase):
    """Queries and JS objects of different pages can share a name; the open page's one is meant."""

    def homonyms(self, *pages):
        self.use(widgets={"0": root_widget(["tb"]), "tb": table()},
                 actions=[{"config": {"id": f"q_{p}", "name": "q_lista", "pageId": p}, "data": {"body": [{p: 1}]}} for p in pages],
                 jsActions=[{"config": {"id": f"j_{p}", "name": "TelaJS", "pageId": p,
                                        "actions": [{"id": f"f_{p}", "name": "iniciar"}]}} for p in pages])

    def test_run_behaviour_targets_the_open_page(self):
        self.homonyms("p2", "p1")
        out = self.run_tool(server.set_run_behaviour([
            {"query": "q_lista", "behaviour": "MANUAL"},
            {"js_object": "TelaJS", "function": "iniciar", "behaviour": "ON_PAGE_LOAD"}]))
        self.assertEqual([r["id"] for r in out["results"]], ["q_p1", "f_p1"])

    def test_run_behaviour_does_not_reach_another_page_by_name(self):
        self.homonyms("p2")
        out = self.run_tool(server.set_run_behaviour([{"query": "q_lista", "behaviour": "MANUAL"}]))
        self.assertIn("p2", out["results"][0]["error"])

    def test_connect_uses_the_query_of_the_open_page(self):
        self.homonyms("p2", "p1")
        out = self.run_tool(server.connect_widget_data("tb", "q_lista"))
        self.assertEqual([c["id"] for c in out["columns"]], ["p1"])


class QueryTests(SagaCase):
    CONFIG = {"httpMethod": "GET", "path": "/x", "timeoutInMillisecond": 10000,
              "headers": [{"key": "Authorization", "value": "Bearer {{appsmith.store.t}}"}],
              "queryParameters": [{"key": "apikey", "value": SECRET}], "formData": {"outro": {"data": 1}}}

    def setUp(self):
        self.use(actions=[{"config": {"id": "q1", "name": "q1", "pluginId": "plg", "actionConfiguration": self.CONFIG}}],
                 plugins=[{"id": "plg", "packageName": "restapi-plugin"}])

    def sent(self):
        return [f["body"]["actionConfiguration"] for c in self.client.calls for f in c["fetches"]
                if f["method"] == "PUT" and f["url"].endswith("/actions/q1")][-1]

    def test_update_keeps_a_stored_secret_it_never_shows(self):
        out = self.run_tool(server.update_queries([{"query_id": "q1", "action_config": {"path": "/y"}}]))
        self.assertEqual(self.sent()["path"], "/y")
        self.assertEqual(self.sent()["queryParameters"], self.CONFIG["queryParameters"])
        self.assertNotIn(SECRET, json.dumps(out))

    def test_update_registers_the_bindings_of_the_merged_config(self):
        self.run_tool(server.update_queries([{"query_id": "q1", "action_config": {"body": "{{inp.text}}"}}]))
        sent = [f["body"] for c in self.client.calls for f in c["fetches"] if f["method"] == "PUT"][-1]
        self.assertEqual(keys(sent["dynamicBindingPathList"]), ["body", "headers[0].value"])

    def test_json_body_keeps_the_existing_headers(self):
        self.run_tool(server.update_queries([{"query_id": "q1", "json_body": {"a": 1}}]))
        sent = self.sent()
        self.assertEqual([h["key"] for h in sent["headers"]], ["Content-Type", "Authorization"])
        self.assertEqual(sent["formData"], {"outro": {"data": 1}, "apiContentType": "application/json"})

    def test_a_redacted_value_is_never_written_back(self):
        config = self.run_tool(server.get_queries(["q1"]))[0]["actionConfiguration"]
        self.assertIn("[REDACTED]", json.dumps(config))
        for call in (server.update_queries([{"query_id": "q1", "action_config": config}]),
                     server.create_queries([{"name": "q2", "datasource_id": "d", "action_config": config}]),
                     server.update_datasources([{"datasource_id": "d", "datasource_config": {"authentication": {"password": "[REDACTED]"}}}])):
            with self.assertRaisesRegex(ValueError, "REDACTED"):
                self.run_tool(call)

    def test_the_editor_has_the_new_config_before_the_tool_returns(self):
        self.run_tool(server.update_queries([{"query_id": "q1", "action_config": {"path": "/y"}}]))
        self.assertEqual(self.client.last["actionPaths"]["q1"], "/y")

    def test_dump_state_hides_secrets(self):
        self.client.seed["datasources"] = [{"id": "d1", "name": "d1", "datasourceStorages": {
            "e": {"datasourceConfiguration": {"authentication": {"username": "u", "password": SECRET}}}}}]
        out = json.dumps(self.run_tool(server.dump_state(verbose=True)))
        self.assertNotIn(SECRET, out)
        self.assertIn("appsmith.store.t", out)

    def test_the_policy_judges_the_body_exactly_as_saved(self):
        # Anything the read tool rewrote in the body could hide a statement from the policy.
        body = "SELECT 1 WHERE '://a:'='';EXEC[sp_x]--@'"
        self.use(actions=[{"config": {"id": "q1", "name": "q1", "pluginId": "plg", "actionConfiguration": {"body": body}}}],
                 plugins=[{"id": "plg", "packageName": "mssql-plugin"}])
        self.assertEqual(self.run_tool(server.get_queries(["q1"]))[0]["actionConfiguration"]["body"], body)
        self.assertTrue(self.run_tool(server.execute_queries(["q1"]))[0]["blocked"])

    def test_passwords_inside_urls_are_hidden(self):
        self.use(datasources=[{"id": "d1", "name": "d1", "datasourceStorages": {
            "e": {"datasourceConfiguration": {"url": f"mongodb://u:{SECRET}@host/db"}}}}])
        out = json.dumps(self.run_tool(server.get_datasource("d1")))
        self.assertNotIn(SECRET, out)
        self.assertIn("host/db", out)

    def test_set_store_does_not_return_the_other_values(self):
        out = self.run_tool(server.set_store([{"key": "a", "value": SECRET}]))
        self.assertNotIn(SECRET, json.dumps(out))
        self.assertEqual(out["applied"][0]["key"], "a")


class CustomWidgetTests(SagaCase):
    def use_custom(self, wtype="CUSTOM_WIDGET", **extra):
        self.use(widgets={"0": root_widget(["c"]), "c": widget("c", "cw", wtype, srcDoc={"html": "<p>a</p>", "css": "", "js": "let a = 1;"})}, **extra)

    FAIL = [{"match": "/api/v1/layouts/", "method": "PUT", "status": 500, "body": {}}]

    def test_a_failed_save_is_never_reported_as_synced(self):
        self.use_custom(responses=self.FAIL)
        patched = self.run_tool(server.patch_widget_code([{"widget_id": "c", "field": "js", "old": "1", "new": "2"}]))
        updated = self.run_tool(server.update_custom_widget("c", default_model={"a": 1}))
        deleted = self.run_tool(server.delete_custom_widget("c"))
        for out in (patched[0], updated, deleted):
            self.assertFalse(out.get("synced"), out)
            self.assertIn("500", json.dumps(out))

    def test_create_reports_the_save(self):
        # As in the real editor, a new widget comes with theme bindings, and one of them is replaced.
        self.use(defaults={"CUSTOM_WIDGET": {"srcDoc": {}, "boxShadow": "{{appsmith.theme.boxShadow.appBoxShadow}}",
                                             "dynamicBindingPathList": [{"key": "boxShadow"}]}})
        out = self.run_tool(server.create_custom_widget(html="<p>x</p>", name="cw_novo"))
        self.assertTrue(out["synced"] and out["persisted"], out)
        node = find_node(self.client.persisted_dsl(), out["widgetId"])
        self.assertIn("x", node["uncompiledSrcDoc"]["html"])
        self.use(responses=self.FAIL)
        out = self.run_tool(server.create_custom_widget(html="<p>x</p>"))
        self.assertFalse(out["synced"])
        self.assertIn("500", out["error"])

    def test_the_responsive_custom_widget_can_be_read_and_edited(self):
        self.use_custom("WDS_CUSTOM_WIDGET")
        self.assertIn("srcDoc", self.run_tool(server.get_custom_widget("c")))
        out = self.run_tool(server.patch_widget_code([{"widget_id": "c", "field": "js", "old": "1", "new": "2"}]))
        self.assertTrue(out[0].get("synced"), out)

    def test_in_a_ui_module_the_root_means_the_module_canvas(self):
        from tests.test_module_context import module_seed
        self.client = FakeClient(module_seed())
        server.client = self.client
        out = self.run_tool(server.create_custom_widget(html="<p>x</p>"))
        self.assertEqual(out["parent"], "module-canvas-0")
        added = self.run_tool(server.add_widgets([{"widget_type": "TEXT_WIDGET", "left": 0, "top": 0, "columns": 8, "rows": 4}]))
        self.assertEqual(added[0]["parent"], "module-canvas-0")


class PreviewTabTests(unittest.TestCase):
    def preview(self, persist):
        client = unittest.mock.AsyncMock()
        client.run_snippet.return_value = {"widgetId": "t", "original": "Aba 1"}
        client.capture_screenshot.return_value = "aGk="
        with unittest.mock.patch.multiple(server, client=client, _persist_layout=unittest.mock.AsyncMock(side_effect=persist),
                                          _reload_editor=unittest.mock.AsyncMock()):
            return asyncio.run(server._preview_tab("t", "Aba 2"))

    def test_ok(self):
        self.assertTrue(self.preview([{"persisted": True}, {"persisted": True}]).data)

    def test_a_tab_left_changed_is_reported(self):
        with self.assertRaisesRegex(RuntimeError, "Aba 1"):
            self.preview([{"persisted": True}, {"persisted": False, "error": "HTTP 500"}])

    def test_no_screenshot_of_a_change_that_was_not_saved(self):
        with self.assertRaisesRegex(RuntimeError, "HTTP 500"):
            self.preview([{"persisted": False, "error": "HTTP 500"}, {"persisted": True}])


if __name__ == "__main__":
    unittest.main()
