"""The workflow editor as a build context: open_workflow, queries/JS created inside a workflow,
the Main entry-point guard, and widget tools refused there."""

import asyncio
import unittest

from appsmith_mcp import server
from tests.snippet_harness import FakeClient, root_widget

OK = {"responseMeta": {"status": 200, "success": True}}
MAIN = "export default {\n  async executeWorkflow(data) {\n    return true;\n  }\n}"
NO_ENTRY = "export default {\n  async run(data) {\n    return true;\n  }\n}"


def ok(data):
    return {**OK, "data": data}


def workflow_editor(**extra):
    """The store as the workflow editor holds it for workflow wf1."""
    return {
        "url": "http://appsmith/workflow/wf1/jsObjects/js1",
        "workflows": {"wf1": {"id": "wf1", "name": "zz-wf", "workspaceId": "ws1", "mainJsObjectId": "js1"}},
        "jsActions": [{"isLoading": False, "config": {"id": "js1", "name": "Main", "workflowId": "wf1",
                                                      "body": MAIN, "actions": [{"name": "executeWorkflow"}]}}],
        "ui": {"selectedWorkspace": {"workspace": {"id": "ws1"}},
               "applications": {"currentApplication": {}},
               "editor": {"currentWorkflowId": "wf1", "isWorkflowEditorInitialized": True, "loadingStates": {}},
               "users": {"featureFlag": {"data": {"release_workflows_enabled": True}}}},
        "datasources": [{"id": "ds1", "pluginId": "mssql", "workspaceId": "ws1"}],
        "plugins": [{"id": "mssql", "packageName": "mssql-plugin", "type": "DB"}, {"id": "jsplg", "type": "JS"}],
        **extra,
    }


def seed(**extra):
    return {"widgets": {"0": root_widget()}, "responses": [], **workflow_editor(), **extra}


class WorkflowContextTests(unittest.TestCase):
    def use(self, s):
        self.client = FakeClient(s)
        server.client = self.client
        server.ready = True

    def fetches(self, method, part):
        return [f for c in self.client.calls for f in c["fetches"] if f["method"] == method and part in f["url"]]

    def dispatched(self, type_):
        return [d for c in self.client.calls for d in c["dispatched"] if d["type"] == type_]

    def test_build_context_reports_workflow(self):
        self.use(seed())
        ctx = asyncio.run(server.get_build_context())
        self.assertEqual((ctx["context"], ctx["workflowId"], ctx["workflowName"], ctx["mainJsObjectId"], ctx["ready"]),
                         ("workflow", "wf1", "zz-wf", "js1", True))

    def test_create_queries_in_workflow_uses_workflow_context(self):
        self.use(seed(responses=[{"match": "/api/v1/actions", "method": "POST",
                                  "body": ok({"id": "q1", "name": "q_read"})}]))
        out = asyncio.run(server.create_queries([{"name": "q_read", "datasource_id": "ds1",
                                                  "action_config": {"body": "SELECT 1"}}]))
        self.assertEqual(out[0]["id"], "q1")
        body = self.fetches("POST", "/api/v1/actions")[0]["body"]
        self.assertEqual((body["workflowId"], body["contextType"]), ("wf1", "WORKFLOW"))
        self.assertNotIn("pageId", body)
        self.assertTrue(self.dispatched("FETCH_WORKFLOW_ACTIONS_INIT"))

    def test_create_js_objects_in_workflow_uses_workflow_context(self):
        self.use(seed(responses=[{"match": "/api/v1/collections/actions", "method": "POST",
                                  "body": ok({"id": "js2", "name": "Helpers"})}]))
        asyncio.run(server.create_js_objects([{"name": "Helpers", "body": "export default {\n  a() { return 1; }\n}"}]))
        body = self.fetches("POST", "/api/v1/collections/actions")[0]["body"]
        self.assertEqual((body["workflowId"], body["contextType"]), ("wf1", "WORKFLOW"))
        self.assertTrue(self.dispatched("FETCH_WORKFLOW_JS_ACTIONS_INIT"))

    def test_main_without_execute_workflow_is_refused(self):
        self.use(seed())
        with self.assertRaises(ValueError) as cm:
            asyncio.run(server.update_js_objects([{"js_object_id": "js1", "body": NO_ENTRY}]))
        self.assertIn("executeWorkflow", str(cm.exception))
        self.assertEqual(self.dispatched("UPDATE_JS_ACTION_BODY_INIT"), [])

    def test_patch_main_removing_execute_workflow_is_refused(self):
        self.use(seed())
        out = asyncio.run(server.patch_js_objects([{"target_id": "js1", "old": "executeWorkflow", "new": "run"}]))
        self.assertIn("executeWorkflow", out[0]["error"])
        self.assertEqual(self.dispatched("UPDATE_JS_ACTION_BODY_INIT"), [])

    def test_module_context_unchanged(self):
        s = seed(responses=[{"match": "/api/v1/actions", "method": "POST", "body": ok({"id": "q1", "name": "q_read"})}],
                 url="http://appsmith/pkg/pk1/m1/edit", workflows={})
        s["ui"]["editor"] = {"currentModuleId": "m1", "currentPackageId": "pk1", "loadingStates": {}}
        self.use(s)
        asyncio.run(server.create_queries([{"name": "q_read", "datasource_id": "ds1", "action_config": {"body": "SELECT 1"}}]))
        body = self.fetches("POST", "/api/v1/actions")[0]["body"]
        self.assertEqual((body["moduleId"], body["contextType"]), ("m1", "MODULE"))
        self.assertNotIn("workflowId", body)

    def stale_on_app_page(self, **extra):
        """Back on an app page, the store may still hold the last workflow's id."""
        s = seed(url="http://appsmith/app/workflow/page1-p1/edit", **extra)
        s["ui"]["applications"] = {"currentApplication": {"id": "a1", "workspaceId": "ws1"}}
        s["ui"]["editor"]["currentPageId"] = "p1"
        return s

    def test_stale_workflow_id_on_app_page_is_page_context(self):
        self.use(self.stale_on_app_page())
        ctx = asyncio.run(server.get_build_context())
        self.assertEqual(ctx["context"], "page")

    def test_create_queries_on_app_page_with_stale_workflow_id_uses_page(self):
        self.use(self.stale_on_app_page(responses=[{"match": "/api/v1/actions", "method": "POST",
                                                     "body": ok({"id": "q1", "name": "q_read"})}]))
        asyncio.run(server.create_queries([{"name": "q_read", "datasource_id": "ds1", "action_config": {"body": "SELECT 1"}}]))
        body = self.fetches("POST", "/api/v1/actions")[0]["body"]
        self.assertNotIn("workflowId", body)
        self.assertEqual(body["pageId"], "p1")

    def test_create_js_objects_on_app_page_with_stale_workflow_id_uses_page(self):
        self.use(self.stale_on_app_page())
        asyncio.run(server.create_js_objects([{"name": "Helpers", "body": "export default {\n  a() { return 1; }\n}"}]))
        self.assertEqual(self.fetches("POST", "/api/v1/collections/actions"), [])
        self.assertTrue(self.dispatched("CREATE_JS_ACTION_INIT"))

    def test_widget_tool_works_on_app_page_with_stale_workflow_id(self):
        self.use(self.stale_on_app_page())
        asyncio.run(server.add_widgets([{"widget_type": "TEXT_WIDGET", "name": "T1"}]))
        self.assertTrue(self.dispatched("WIDGET_ADD_CHILD"))

    def test_widget_tool_refused_in_workflow_context(self):
        self.use(seed())
        with self.assertRaises(ValueError) as cm:
            asyncio.run(server.add_widgets([{"widget_type": "TEXT_WIDGET", "name": "T1"}]))
        self.assertIn("workflow", str(cm.exception))
        self.assertEqual(self.dispatched("WIDGET_ADD_CHILD"), [])

    def test_open_workflow_navigates_and_waits(self):
        app = {"widgets": {"0": root_widget()}, "responses": [],
               "ui": {"applications": {"currentApplication": {"id": "a1", "workspaceId": "ws1"}},
                      "editor": {"currentPageId": "p1", "loadingStates": {}}},
               "afterNavigate": workflow_editor()}
        self.use(app)
        out = asyncio.run(server.open_workflow("wf1", timeout=2))
        self.assertEqual(self.client.navigations, ["http://appsmith/workflow/wf1"])
        self.assertEqual((out["opened"], out["context"]["context"]), ("zz-wf", "workflow"))

    def test_create_workflow_with_main_applies_body(self):
        created = {"id": "wf1", "name": "zz-wf", "workspaceId": "ws1", "mainJsObjectId": "js1"}
        app = {"widgets": {"0": root_widget()},
               "responses": [{"match": "/api/v1/workflows?workspaceId=ws1", "method": "POST", "body": ok(created)},
                             {"match": "/api/v1/workflows?workspaceId=ws1", "method": "GET", "body": ok([created])}],
               "ui": {"applications": {"currentApplication": {"id": "a1", "workspaceId": "ws1"}},
                      "editor": {"currentPageId": "p1", "loadingStates": {}}},
               "afterNavigate": workflow_editor(jsActions=[{"isLoading": False, "config": {
                   "id": "js1", "name": "Main", "workflowId": "wf1", "body": "", "actions": []}}])}
        self.use(app)
        out = asyncio.run(server.create_workflow("zz-wf", main_body=MAIN))
        self.assertEqual((out["id"], out["persisted"]), ("wf1", True))
        self.assertEqual(out["main"]["functionNames"], ["executeWorkflow"])
        self.assertTrue(out["main"]["persisted"])


if __name__ == "__main__":
    unittest.main()
