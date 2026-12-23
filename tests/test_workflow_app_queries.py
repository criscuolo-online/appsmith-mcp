"""Workflow queries in apps (workflow-plugin), schedules, export/import and the approval page."""

import asyncio
import json
import unittest
from unittest.mock import AsyncMock, patch

from appsmith_mcp import server
from tests.snippet_harness import FakeClient, root_widget
from tests.test_workflow_runs import export_of

OK = {"responseMeta": {"status": 200, "success": True}}


def ok(data):
    return {**OK, "data": data}


def workflow(**extra):
    return {"id": "wf1", "name": "zz-wf", "workspaceId": "ws1", "mainJsObjectId": "js1",
            "lastDeployedAt": "2026-12-11T10:00:00Z", "modifiedAt": "2026-12-11T10:00:00Z",
            "tokenGenerated": False, **extra}


READ_Q = {"id": "q1", "name": "q_read", "pluginId": "mssql", "pluginType": "DB", "pluginPackageName": "mssql-plugin",
          "actionConfiguration": {"body": "SELECT 1"}, "updatedAt": "2026-12-11T09:59:00Z"}
WRITE_Q = {"id": "q2", "name": "q_save", "pluginId": "mssql", "pluginType": "DB", "pluginPackageName": "mssql-plugin",
           "actionConfiguration": {"body": "DELETE FROM t"}, "updatedAt": "2026-12-11T09:59:00Z"}
SCHEDULE = {"s1": {"name": "Untitled schedule 1", "state": "ACTIVE",
                   "scheduleSpec": {"cronExpressions": ["0 9 * * 1"], "timeZoneName": "America/Sao_Paulo"},
                   "triggerData": {"appsmithMessage": "{\"x\":1}"}}}


def seed(responses=(), actions=(READ_Q,), wf=None, published=None):
    return {"widgets": {"0": root_widget()},
            "plugins": [{"id": "mssql", "packageName": "mssql-plugin", "type": "DB"},
                        {"id": "wfplg", "packageName": "workflow-plugin", "type": "API"}],
            "ui": {"selectedWorkspace": {"workspace": {"id": "ws1"}},
                   "applications": {"currentApplication": {"id": "app1", "workspaceId": "ws1"}},
                   "editor": {"currentPageId": "p1", "loadingStates": {}},
                   "users": {"featureFlag": {"data": {"release_workflows_enabled": True}}}},
            "responses": list(responses) + [
                {"match": "/api/v1/workflows?workspaceId=ws1", "method": "GET", "body": ok([wf or workflow()])},
                {"match": "/api/v1/actions?workflowId=wf1", "body": ok(list(actions))},
                {"match": "/api/v1/collections/actions?workflowId=wf1", "body": ok([])},
                {"match": "/api/v1/workflows/export/wf1", "body": export_of(list(actions), published)},
                {"match": "/api/v1/workflows/wf1", "method": "GET", "body": ok(wf or workflow())},
            ]}


class _Base(unittest.TestCase):
    def use(self, s):
        self.client = FakeClient(s)
        server.client = self.client
        server.ready = True

    def fetches(self, method, part):
        return [f for c in self.client.calls for f in c["fetches"] if f["method"] == method and part in f["url"]]


class WorkflowAppQueryTests(_Base):
    def test_create_trigger_query_maps_config(self):
        self.use(seed([{"match": "/api/v1/actions", "method": "POST", "body": ok({"id": "a9", "name": "runWf"})}]))
        out = asyncio.run(server.create_queries([{"name": "runWf", "workflow": {
            "workflow_id": "wf1", "request_type": "trigger", "trigger_data": "{{ {id: Table1.selectedRow.id} }}"}}]))
        self.assertEqual(out[0]["id"], "a9")
        body = self.fetches("POST", "/api/v1/actions")[0]["body"]
        form = body["actionConfiguration"]["formData"]
        self.assertEqual(form["workflowId"], {"data": "wf1"})
        self.assertEqual(form["requestType"], {"data": "TRIGGER_WORKFLOW"})
        self.assertEqual(form["triggerData"], {"data": "{{ {id: Table1.selectedRow.id} }}"})
        self.assertEqual(body["datasource"], {"name": "DEFAULT_REST_DATASOURCE", "pluginId": "wfplg",
                                              "workspaceId": "ws1", "datasourceConfiguration": {}})
        self.assertEqual(body["pluginId"], "wfplg")
        self.assertEqual((body["pageId"], body["applicationId"]), ("p1", "app1"))
        self.assertIn({"key": "formData.triggerData.data"}, body["dynamicBindingPathList"])

    def test_create_get_requests_query_defaults(self):
        self.use(seed([{"match": "/api/v1/actions", "method": "POST", "body": ok({"id": "a8", "name": "reqs"})}]))
        asyncio.run(server.create_queries([{"name": "reqs", "workflow": {"workflow_id": "wf1", "request_type": "get_requests"}}]))
        form = self.fetches("POST", "/api/v1/actions")[0]["body"]["actionConfiguration"]["formData"]
        self.assertEqual((form["requestType"], form["requestStatus"], form["limit"], form["skip"]),
                         ({"data": "GET_REQUESTS"}, {"data": "PENDING"}, {"data": "10"}, {"data": "0"}))

    def test_create_query_unknown_workflow_refused(self):
        self.use(seed())
        with self.assertRaises(ValueError) as cm:
            asyncio.run(server.create_queries([{"name": "x", "workflow": {"workflow_id": "nope", "request_type": "trigger"}}]))
        self.assertIn("nope", str(cm.exception))
        self.assertEqual(self.fetches("POST", "/api/v1/actions"), [])

    def test_create_query_unknown_request_type_refused(self):
        self.use(seed())
        with self.assertRaises(ValueError):
            asyncio.run(server.create_queries([{"name": "x", "workflow": {"workflow_id": "wf1", "request_type": "delete"}}]))


def wf_action(request_type, workflow_id="wf1"):
    return {"id": "a1", "name": "wfQuery", "pluginPackageName": "workflow-plugin",
            "actionConfiguration": {"formData": {"workflowId": {"data": workflow_id},
                                                 "requestType": {"data": request_type}}}}


class WorkflowAppQueryExecutionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        for p in (patch.object(server, "ensure_ready", new=AsyncMock()),):
            p.start()
            self.addAsyncCleanup(p.stop) if hasattr(self, "addAsyncCleanup") else None
        self.addCleanup(patch.stopall)
        self.run_snippet = patch.object(server.client, "run_snippet", new=AsyncMock()).start()

    async def test_execute_get_requests_query_allowed(self):
        self.run_snippet.side_effect = [[wf_action("GET_APPROVAL_REQUESTS")], [{"id": "a1", "ok": True, "body": []}]]
        out = await server.execute_queries(["a1"])
        self.assertEqual(out, [{"id": "a1", "ok": True, "body": []}])

    async def test_execute_trigger_query_blocked_by_write_query(self):
        info = {"id": "wf1", "name": "zz-wf", "deployed": True, "lastDeployedAt": "2026-12-11T10:00:00Z",
                "queries": [READ_Q], "jsObjects": []}
        self.run_snippet.side_effect = [[wf_action("TRIGGER_WORKFLOW")], info, {"queries": [WRITE_Q]}]
        out = await server.execute_queries(["a1"])
        self.assertTrue(out[0]["blocked"])
        self.assertIn("q_save", out[0]["error"])
        self.assertEqual(self.run_snippet.await_count, 3)

    async def test_execute_trigger_query_allowed_when_workflow_reads_only(self):
        info = {"id": "wf1", "name": "zz-wf", "deployed": True, "lastDeployedAt": "2026-12-11T10:00:00Z",
                "modifiedAt": "2026-12-11T10:00:00Z", "queries": [READ_Q], "jsObjects": []}
        self.run_snippet.side_effect = [[wf_action("TRIGGER_WORKFLOW")], info, {"queries": [READ_Q]},
                                        [{"id": "a1", "ok": True}]]
        out = await server.execute_queries(["a1"])
        self.assertEqual(out, [{"id": "a1", "ok": True}])

    async def test_execute_trigger_query_blocked_when_the_deployed_version_cannot_be_read(self):
        info = {"id": "wf1", "name": "zz-wf", "deployed": True, "lastDeployedAt": "2026-12-11T10:00:00Z",
                "modifiedAt": "2026-12-11T10:00:00Z", "queries": [READ_Q], "jsObjects": []}
        self.run_snippet.side_effect = [[wf_action("TRIGGER_WORKFLOW")], info, {"error": "boom"}]
        out = await server.execute_queries(["a1"])
        self.assertTrue(out[0]["blocked"])
        self.assertIn("boom", out[0]["error"])
        self.assertEqual(self.run_snippet.await_count, 3)

    async def test_execute_form_get_requests_query_allowed(self):
        self.run_snippet.side_effect = [[wf_action("GET_REQUESTS")], [{"id": "a1", "ok": True, "body": []}]]
        out = await server.execute_queries(["a1"])
        self.assertEqual(out, [{"id": "a1", "ok": True, "body": []}])

    async def test_execute_trigger_query_with_bound_workflow_id_blocked(self):
        self.run_snippet.side_effect = [[wf_action("TRIGGER_WORKFLOW", "{{ Select1.selectedOptionValue }}")]]
        out = await server.execute_queries(["a1"])
        self.assertTrue(out[0]["blocked"])
        self.assertEqual(self.run_snippet.await_count, 1)


class WorkflowExtraFeatureTests(_Base):
    def test_set_schedule_builds_spec_and_confirms(self):
        self.use(seed([
            {"match": "/api/v1/workflows/wf1/schedules", "method": "POST", "body": ok(workflow(schedules=SCHEDULE))},
            {"match": "/api/v1/workflows/wf1", "method": "GET",
             "bodies": [ok(workflow()), ok(workflow()), ok(workflow(schedules=SCHEDULE))]},
        ]))
        out = asyncio.run(server.set_workflow_schedule("wf1", "0 9 * * 1", timezone="America/Sao_Paulo",
                                                       data={"x": 1}))
        body = self.fetches("POST", "/api/v1/workflows/wf1/schedules")[0]["body"]
        self.assertEqual(body["scheduleSpec"], {"cronExpressions": ["0 9 * * 1"], "timeZoneName": "America/Sao_Paulo"})
        self.assertEqual(json.loads(body["triggerData"]["appsmithMessage"]), {"x": 1})
        self.assertEqual(body["state"], "ACTIVE")
        self.assertEqual((out["scheduleId"], out["enabled"], out["persisted"]), ("s1", True, True))

    def test_enable_schedule_blocked_when_the_deployed_version_writes(self):
        self.use(seed(published=(READ_Q, WRITE_Q)))
        out = asyncio.run(server.set_workflow_schedule("wf1", "0 9 * * 1"))
        self.assertTrue(out["blocked"])
        self.assertEqual(self.fetches("POST", "/schedules"), [])

    def test_bad_cron_refused(self):
        self.use(seed())
        with self.assertRaises(ValueError):
            asyncio.run(server.set_workflow_schedule("wf1", "every monday"))
        self.assertEqual(self.client.calls, [])

    def test_enable_schedule_blocked_by_write_query(self):
        self.use(seed(actions=(WRITE_Q,)))
        out = asyncio.run(server.set_workflow_schedule("wf1", "0 9 * * 1"))
        self.assertTrue(out["blocked"])
        self.assertEqual(self.fetches("POST", "/schedules"), [])

    def test_disabled_schedule_is_not_assessed(self):
        inactive = {"s1": {**SCHEDULE["s1"], "state": "INACTIVE"}}
        self.use(seed([
            {"match": "/api/v1/workflows/wf1/schedules", "method": "POST", "body": ok(workflow(schedules=inactive))},
            {"match": "/api/v1/workflows/wf1", "method": "GET", "bodies": [ok(workflow()), ok(workflow(schedules=inactive))]},
        ], actions=(WRITE_Q,)))
        out = asyncio.run(server.set_workflow_schedule("wf1", "0 9 * * 1", enabled=False))
        self.assertEqual((out["enabled"], out["persisted"]), (False, True))

    def test_list_schedules(self):
        self.use(seed(wf=workflow(schedules=SCHEDULE)))
        out = asyncio.run(server.list_workflow_schedules("wf1"))
        self.assertEqual(out, [{"scheduleId": "s1", "name": "Untitled schedule 1", "enabled": True,
                                "cron": "0 9 * * 1", "timezone": "America/Sao_Paulo", "data": {"x": 1}}])

    def test_schedule_state_change_confirms(self):
        inactive = {"s1": {**SCHEDULE["s1"], "state": "INACTIVE"}}
        self.use(seed([
            {"match": "/api/v1/workflows/wf1/schedules/s1/changeState", "method": "PUT", "body": ok(workflow(schedules=inactive))},
            {"match": "/api/v1/workflows/wf1", "method": "GET", "bodies": [ok(workflow(schedules=SCHEDULE)), ok(workflow(schedules=inactive))]},
        ]))
        out = asyncio.run(server.set_workflow_schedule_state("wf1", "s1", enabled=False))
        self.assertEqual(out, {"scheduleId": "s1", "enabled": False, "persisted": True})
        self.assertEqual(self.fetches("PUT", "/changeState")[0]["body"], {"state": "INACTIVE"})

    def test_export_workflow_redacts_headers(self):
        exported = {"exportedWorkflow": {"name": "zz-wf"}, "actionList": [
            {"name": "api", "actionConfiguration": {"headers": [{"key": "Authorization", "value": "Bearer abc"}]}}]}
        self.use(seed([{"match": "/api/v1/workflows/export/wf1", "body": exported}]))
        out = asyncio.run(server.export_workflow("wf1"))
        self.assertNotIn("Bearer abc", json.dumps(out))
        self.assertEqual(out["exportedWorkflow"]["name"], "zz-wf")

    def test_import_workflow_posts_multipart(self):
        self.use(seed([{"match": "/api/v1/workflows/import/ws1", "method": "POST",
                        "body": ok({"workflow": workflow(id="wf5", name="zz-imp"), "isPartialImport": False})}]))
        out = asyncio.run(server.import_workflow({"exportedWorkflow": {"name": "zz-imp"}}, workspace_id="ws1"))
        self.assertEqual((out["id"], out["name"], out["isPartialImport"]), ("wf5", "zz-imp", False))
        self.assertEqual(len(self.fetches("POST", "/api/v1/workflows/import/ws1")), 1)

    def test_create_approval_page(self):
        self.use(seed([{"match": "/api/v1/workflows/createResolutionPage", "method": "POST",
                        "body": ok({"id": "p9", "name": "Approvals"})}]))
        out = asyncio.run(server.create_workflow_approval_page("wf1"))
        body = self.fetches("POST", "/createResolutionPage")[0]["body"]
        self.assertEqual(body, {"workspaceId": "ws1", "workflowId": "wf1", "applicationId": "app1"})
        self.assertEqual((out["pageId"], out["applicationId"]), ("p9", "app1"))


if __name__ == "__main__":
    unittest.main()
