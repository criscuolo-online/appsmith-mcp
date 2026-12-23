"""Workflow tools: list / get / create / rename / delete, through the workflow editor's REST endpoints."""

import asyncio
import json
import unittest

from appsmith_mcp import server
from tests.snippet_harness import FakeClient, root_widget
from tests.test_workflow_runs import export_of

OK = {"responseMeta": {"status": 200, "success": True}}
SECRET = "wf-api-key-SECRET"


def ok(data):
    return {**OK, "data": data}


def workflow(**extra):
    return {"id": "wf1", "name": "zz-wf", "workspaceId": "ws1", "mainJsObjectId": "js1",
            "lastDeployedAt": None, "tokenGenerated": False, **extra}


WF_ACTIONS = [{
    "id": "q1", "name": "q_read", "workflowId": "wf1", "contextType": "WORKFLOW", "pluginId": "mssql",
    "pluginType": "DB", "datasource": {"id": "ds1", "name": "Main DB"},
    "actionConfiguration": {"body": "SELECT 1"},
}, {
    "id": "q2", "name": "api_call", "workflowId": "wf1", "contextType": "WORKFLOW", "pluginId": "rest",
    "pluginType": "API", "datasource": {"id": "ds2", "name": "Rest"},
    "actionConfiguration": {"httpMethod": "GET", "headers": [{"key": "Authorization", "value": "Bearer abc"}]},
}]
WF_JS = [{"id": "js1", "name": "Main", "workflowId": "wf1", "body": "export default { async executeWorkflow(data) { return true; } }"}]


def seed(responses, **extra):
    return {"widgets": {"0": root_widget()}, "responses": responses,
            "plugins": [{"id": "mssql", "packageName": "mssql-plugin", "type": "DB"},
                        {"id": "rest", "packageName": "restapi-plugin", "type": "API"}],
            "ui": {"selectedWorkspace": {"workspace": {"id": "ws1"}},
                   "applications": {"currentApplication": {"id": "app1", "workspaceId": "ws1"}},
                   "editor": {"currentPageId": "p1", "loadingStates": {}},
                   "users": {"featureFlag": {"data": {"release_workflows_enabled": True}}}},
            **extra}


def get_responses(wf=None):
    return [
        {"match": "/api/v1/actions?workflowId=wf1", "body": ok(WF_ACTIONS)},
        {"match": "/api/v1/collections/actions?workflowId=wf1", "body": ok(WF_JS)},
        {"match": "/api/v1/workflows/wf1", "method": "GET", "body": ok(wf or workflow())},
    ]


class WorkflowToolTests(unittest.TestCase):
    def use(self, s):
        self.client = FakeClient(s)
        server.client = self.client
        server.ready = True

    def fetches(self, method, part):
        return [f for c in self.client.calls for f in c["fetches"] if f["method"] == method and part in f["url"]]

    def test_list_workflows_hides_webhook_url(self):
        wf = workflow(tokenGenerated=True, webhookUrl=f"https://host/api/v1/workflows/trigger/wf1?key={SECRET}",
                      lastDeployedAt="2026-12-11T10:00:00Z")
        self.use(seed([{"match": "/api/v1/workflows?workspaceId=ws1", "body": ok([wf])}]))
        out = asyncio.run(server.list_workflows())
        self.assertEqual(out, [{"id": "wf1", "name": "zz-wf", "workspaceId": "ws1",
                                "deployed": True, "webhookEnabled": True}])
        self.assertNotIn(SECRET, json.dumps(out))

    def test_get_workflow_redacts_literal_headers(self):
        self.use(seed(get_responses(workflow(webhookUrl=f"https://h/x?key={SECRET}"))))
        out = asyncio.run(server.get_workflow("wf1"))
        self.assertEqual(out["name"], "zz-wf")
        self.assertEqual(out["mainJsObjectId"], "js1")
        self.assertEqual([q["name"] for q in out["queries"]], ["q_read", "api_call"])
        self.assertEqual(out["queries"][0]["pluginPackageName"], "mssql-plugin")
        self.assertEqual([j["name"] for j in out["jsObjects"]], ["Main"])
        self.assertNotIn("Bearer abc", json.dumps(out))
        self.assertNotIn(SECRET, json.dumps(out))

    def test_create_workflow_posts_to_workspace_and_confirms(self):
        created = workflow(id="wf9", name="zz-new")
        self.use(seed([
            {"match": "/api/v1/workflows?workspaceId=ws1", "method": "POST", "body": ok(created)},
            {"match": "/api/v1/workflows?workspaceId=ws1", "method": "GET", "body": ok([created])},
        ]))
        out = asyncio.run(server.create_workflow("zz-new"))
        self.assertEqual((out["id"], out["name"], out["persisted"]), ("wf9", "zz-new", True))
        post = self.fetches("POST", "/api/v1/workflows?workspaceId=ws1")
        self.assertEqual(post[0]["body"]["name"], "zz-new")

    def test_create_workflow_refuses_main_without_execute_workflow(self):
        self.use(seed([]))
        with self.assertRaises(ValueError) as cm:
            asyncio.run(server.create_workflow("zz-bad", main_body="export default { run() { return 1; } }"))
        self.assertIn("executeWorkflow", str(cm.exception))
        self.assertEqual(self.client.calls, [])

    def test_rename_workflow_puts_full_object_and_rereads(self):
        self.use(seed([
            {"match": "/api/v1/workflows/wf1", "method": "PUT", "body": ok(workflow(name="zz-renamed"))},
            {"match": "/api/v1/workflows/wf1", "method": "GET",
             "bodies": [ok(workflow()), ok(workflow(name="zz-renamed"))]},
        ]))
        out = asyncio.run(server.rename_workflow("wf1", "zz-renamed"))
        self.assertEqual(out, {"id": "wf1", "name": "zz-renamed", "persisted": True})
        put = self.fetches("PUT", "/api/v1/workflows/wf1")[0]["body"]
        self.assertEqual((put["id"], put["name"], put["workspaceId"]), ("wf1", "zz-renamed", "ws1"))

    def test_delete_without_confirm_only_previews(self):
        self.use(seed(get_responses()))
        out = asyncio.run(server.delete_workflows(["wf1"]))
        self.assertEqual(out, {"confirmed": False, "wouldDelete": [{"id": "wf1", "name": "zz-wf"}]})
        self.assertEqual(self.fetches("DELETE", "/api/v1/workflows"), [])

    def test_delete_with_confirm_checks_it_is_gone(self):
        self.use(seed([
            {"match": "/api/v1/workflows/wf1", "method": "DELETE", "body": ok(workflow())},
            {"match": "/api/v1/workflows?workspaceId=ws1", "method": "GET", "body": ok([])},
            {"match": "/api/v1/workflows/wf1", "method": "GET", "body": ok(workflow())},
        ]))
        out = asyncio.run(server.delete_workflows(["wf1"], confirm=True))
        self.assertEqual(out, [{"id": "wf1", "name": "zz-wf", "deleted": True, "persisted": True}])

    def test_unlicensed_instance_gives_clear_error(self):
        s = seed([])
        s["ui"]["users"] = {"featureFlag": {"data": {"release_workflows_enabled": False}}}
        self.use(s)
        out = asyncio.run(server.list_workflows())
        self.assertEqual(out, [{"error": "Workflows are not available on this Appsmith instance",
                                "unavailable": True}])
        self.assertEqual(self.fetches("GET", "/api/v1/workflows"), [])


class DeployWebhookTests(WorkflowToolTests.__bases__[0]):
    use = WorkflowToolTests.use
    fetches = WorkflowToolTests.fetches

    def test_deploy_confirms_by_reread(self):
        self.use(seed([
            {"match": "/api/v1/workflows/publish/wf1", "method": "POST", "body": ok(workflow())},
            {"match": "/api/v1/workflows/wf1", "method": "GET",
             # schedules read, then the deploy's own read before and after
             "bodies": [ok(workflow()), ok(workflow()), ok(workflow(lastDeployedAt="2026-12-11T12:00:00Z"))]},
            {"match": "/api/v1/workflows/export/wf1", "body": export_of([])},
        ]))
        out = asyncio.run(server.deploy_workflow("wf1"))
        self.assertEqual(out, {"id": "wf1", "deployed": True, "lastDeployedAt": "2026-12-11T12:00:00Z",
                               "persisted": True, "upToDate": True})
        self.assertEqual(len(self.fetches("POST", "/api/v1/workflows/publish/wf1")), 1)

    def test_deploy_without_a_new_timestamp_is_not_confirmed(self):
        old = workflow(lastDeployedAt="2026-12-01T09:00:00Z")
        self.use(seed([
            {"match": "/api/v1/workflows/publish/wf1", "method": "POST", "body": ok(old)},
            {"match": "/api/v1/workflows/wf1", "method": "GET", "body": ok(old)},
        ]))
        out = asyncio.run(server.deploy_workflow("wf1"))
        self.assertFalse(out["persisted"])

    def test_enable_webhook_returns_url(self):
        deployed = workflow(lastDeployedAt="2026-12-11T12:00:00Z")
        self.use(seed([
            {"match": "/api/v1/api-key/workflow/wf1", "method": "POST", "body": ok(SECRET)},
            {"match": "/api/v1/workflows/wf1", "method": "GET",
             "bodies": [ok(deployed), ok({**deployed, "tokenGenerated": True})]},
        ]))
        out = asyncio.run(server.set_workflow_webhook("wf1", enabled=True))
        self.assertEqual(out, {"id": "wf1", "webhookEnabled": True, "persisted": True,
                               "url": f"https://appsmith/api/v1/workflows/trigger/wf1?api-key={SECRET}"})

    def test_regenerate_posts_a_new_key(self):
        deployed = workflow(lastDeployedAt="2026-12-11T12:00:00Z", tokenGenerated=True)
        self.use(seed([
            {"match": "/api/v1/api-key/workflow/wf1", "method": "POST", "body": ok("new-key")},
            {"match": "/api/v1/workflows/wf1", "method": "GET", "body": ok(deployed)},
        ]))
        out = asyncio.run(server.set_workflow_webhook("wf1", enabled=True, regenerate=True))
        self.assertTrue(out["url"].endswith("?api-key=new-key"))
        self.assertEqual(len(self.fetches("POST", "/api/v1/api-key/workflow/wf1")), 1)

    def test_enable_when_already_enabled_does_not_replace_the_key(self):
        deployed = workflow(lastDeployedAt="2026-12-11T12:00:00Z", tokenGenerated=True)
        self.use(seed([{"match": "/api/v1/workflows/wf1", "method": "GET", "body": ok(deployed)}]))
        out = asyncio.run(server.set_workflow_webhook("wf1", enabled=True))
        self.assertEqual(self.fetches("POST", "/api/v1/api-key"), [])
        self.assertTrue(out["webhookEnabled"])
        self.assertNotIn("url", out)
        self.assertIn("regenerate", out["note"])

    def test_disable_webhook_returns_no_url(self):
        on = workflow(lastDeployedAt="2026-12-11T12:00:00Z", tokenGenerated=True)
        self.use(seed([
            {"match": "/api/v1/workflows/token/wf1", "method": "DELETE", "body": ok(True)},
            {"match": "/api/v1/workflows/wf1", "method": "GET", "bodies": [ok(on), ok({**on, "tokenGenerated": False})]},
        ]))
        out = asyncio.run(server.set_workflow_webhook("wf1", enabled=False))
        self.assertEqual(out, {"id": "wf1", "webhookEnabled": False, "persisted": True})

    def test_regenerate_requires_enabled(self):
        self.use(seed([]))
        with self.assertRaises(ValueError):
            asyncio.run(server.set_workflow_webhook("wf1", enabled=False, regenerate=True))
        self.assertEqual(self.client.calls, [])

    def test_webhook_on_undeployed_workflow_adds_note(self):
        self.use(seed([
            {"match": "/api/v1/api-key/workflow/wf1", "method": "POST", "body": ok(SECRET)},
            {"match": "/api/v1/workflows/wf1", "method": "GET",
             "bodies": [ok(workflow()), ok(workflow(tokenGenerated=True))]},
        ]))
        out = asyncio.run(server.set_workflow_webhook("wf1", enabled=True))
        self.assertIn("deploy", out["note"])


if __name__ == "__main__":
    unittest.main()
