"""Fixes from the final review of the workflow tools: every way a workflow run can happen, now or
later, goes through the read-only check, and secrets and errors are reported as they are."""

import asyncio
import json
import unittest
from unittest import mock
from unittest.mock import AsyncMock, patch

from appsmith_mcp import server
from appsmith_mcp.workflow_policy import assess_workflow_actions
from tests.snippet_harness import FakeClient, root_widget
from tests.test_workflow_runs import (MAIN, READ_Q, RUNNING, WRITE_Q, _WorkflowTestCase, export_of, ok, seed,
                                      waiting, workflow)

FRESH = "2026-12-11T09:59:00Z"      # before the deploy at 10:00
ACTIVE = {"s1": {"name": "nightly", "state": "ACTIVE",
                 "scheduleSpec": {"cronExpressions": ["0 2 * * *"], "timeZoneName": "UTC"},
                 "triggerData": {"appsmithMessage": "{}"}}}


def wf_query(request_type, target="wf2", name="callOther", workflow_id="wf1"):
    return {"id": f"w-{name}", "name": name, "workflowId": workflow_id, "pluginType": "API",
            "pluginPackageName": "workflow-plugin", "updatedAt": FRESH,
            "actionConfiguration": {"formData": {"workflowId": {"data": target},
                                                 "requestType": {"data": request_type}}}}


def other_workflow(actions):
    """Responses for a second workflow, wf2, deployed at 10:00 and unchanged since."""
    return [
        {"match": "/api/v1/actions?workflowId=wf2", "body": ok(list(actions))},
        {"match": "/api/v1/collections/actions?workflowId=wf2",
         "body": ok([{**MAIN, "id": "js2", "workflowId": "wf2"}])},
        {"match": "/api/v1/workflows/export/wf2", "body": export_of(list(actions), wf_name="zz-two")},
        {"match": "/api/v1/workflows/wf2", "method": "GET", "body": ok(workflow(id="wf2", name="zz-two"))},
    ]


def waiting_run(start):
    run = {"workflowRunId": "r1", "status": RUNNING}
    if start:
        run["startTime"] = start
    return [
        {"match": "/api/v1/workflows/wf1/runs?workflow-mode=EDIT", "body": ok({"runs": []})},
        {"match": "/api/v1/workflows/wf1/runs?workflow-mode=PUBLISHED", "body": ok({"runs": [run]})},
        {"match": "/runs/r1/activities?workflow-mode=PUBLISHED", "body": ok(waiting())},
    ]


# The deployed version is read from the export now: tests/test_workflow_live_fixes.py.


class PausedRunTests(_WorkflowTestCase):
    """I1: a paused run goes on with the code it started with."""

    def test_resolve_refused_when_run_started_before_the_deploy(self):
        self.use(seed(waiting_run("2026-12-11T09:00:00Z")))
        out = asyncio.run(server.resolve_workflow_request("req1", "Approve", workflow_id="wf1"))
        self.assertTrue(out["blocked"])
        self.assertIn("started before", out["error"])
        self.assertEqual(self.fetches("PUT", "/approvalRequest/resolve"), [])

    def test_resolve_refused_when_run_start_is_unknown(self):
        self.use(seed(waiting_run(None)))
        out = asyncio.run(server.resolve_workflow_request("req1", "Approve", workflow_id="wf1"))
        self.assertTrue(out["blocked"])
        self.assertEqual(self.fetches("PUT", "/approvalRequest/resolve"), [])


def info(**extra):
    return {"id": "wf1", "name": "zz-wf", "deployed": True, "lastDeployedAt": "2026-12-11T10:00:00Z",
            "modifiedAt": "2026-12-11T10:00:00Z", "queries": [{**READ_Q, "pluginPackageName": "mssql-plugin"}],
            "jsObjects": [MAIN], **extra}


def app_wf_action(request_type):
    return {"id": "a1", "name": "wfQuery", "pluginPackageName": "workflow-plugin",
            "actionConfiguration": {"formData": {"workflowId": {"data": "wf1"},
                                                 "requestType": {"data": request_type}}}}


class AppResolveQueryTests(unittest.IsolatedAsyncioTestCase):
    """I1: an app resolve query can resume any waiting run of the workflow."""

    async def asyncSetUp(self):
        patch.object(server, "ensure_ready", new=AsyncMock()).start()
        self.addCleanup(patch.stopall)
        self.run_snippet = patch.object(server.client, "run_snippet", new=AsyncMock()).start()

    async def test_resolve_query_blocked_when_a_waiting_run_predates_the_deploy(self):
        old = {"requestId": "req1", "workflowId": "wf1", "runId": "r1", "mode": "PUBLISHED",
               "runStartedAt": "2026-12-11T09:00:00Z", "resolutions": ["Approve"]}
        self.run_snippet.side_effect = [[app_wf_action("RESOLVE_APPROVAL_REQUESTS")], info(),
                                        {"queries": info()["queries"]}, [old]]
        out = await server.execute_queries(["a1"])
        self.assertTrue(out[0]["blocked"])
        self.assertEqual(self.run_snippet.await_count, 4)

    async def test_resolve_query_runs_when_waiting_runs_are_current(self):
        new = {"requestId": "req1", "workflowId": "wf1", "runId": "r1", "mode": "PUBLISHED",
               "runStartedAt": "2026-12-11T10:30:00Z", "resolutions": ["Approve"]}
        self.run_snippet.side_effect = [[app_wf_action("RESOLVE_APPROVAL_REQUESTS")], info(),
                                        {"queries": info()["queries"]}, [new], [{"id": "a1", "ok": True}]]
        out = await server.execute_queries(["a1"])
        self.assertEqual(out, [{"id": "a1", "ok": True}])


PLUGINS = [{"id": "mssql", "packageName": "mssql-plugin", "type": "DB"},
           {"id": "wfplg", "packageName": "workflow-plugin", "type": "API"}]


def page_action(request_type, behaviour="MANUAL"):
    return {"config": {"id": "a1", "name": "runWf", "pageId": "p1", "pluginId": "wfplg", "runBehaviour": behaviour,
                       "actionConfiguration": {"formData": {"workflowId": {"data": "wf1"},
                                                            "requestType": {"data": request_type}}}}}


class AutoRunTests(unittest.TestCase):
    """I2: a query that runs a workflow only runs through execute_queries, never on its own."""

    def use(self, request_type):
        self.client = FakeClient({"widgets": {"0": root_widget()}, "plugins": PLUGINS,
                                  "actions": [page_action(request_type)], "responses": [
            {"match": "/api/v1/actions/runBehaviour/", "method": "PUT",
             "body": {"responseMeta": {"success": True}, "data": {"runBehaviour": "ON_PAGE_LOAD"}}},
            {"match": "/api/v1/pages/p1", "method": "GET",
             "body": {"responseMeta": {"success": True}, "data": {"layouts": [{"layoutOnLoadActions": []}]}}}]})
        server.client = self.client
        server.ready = True

    def puts(self, part):
        return [f for c in self.client.calls for f in c["fetches"] if f["method"] == "PUT" and part in f["url"]]

    def test_set_run_behaviour_refuses_page_load_for_trigger_query(self):
        self.use("TRIGGER_WORKFLOW")
        res = asyncio.run(server.set_run_behaviour([{"query": "runWf", "behaviour": "ON_PAGE_LOAD"}]))
        self.assertIn("MANUAL", res["results"][0]["error"])
        self.assertEqual(self.puts("/runBehaviour/"), [])

    def test_set_run_behaviour_allows_page_load_for_get_requests_query(self):
        self.use("GET_APPROVAL_REQUESTS")
        asyncio.run(server.set_run_behaviour([{"query": "runWf", "behaviour": "ON_PAGE_LOAD"}]))
        self.assertEqual(len(self.puts("/runBehaviour/")), 1)

    def test_set_run_behaviour_allows_page_load_for_the_form_get_requests_type(self):
        self.use("GET_REQUESTS")
        asyncio.run(server.set_run_behaviour([{"query": "runWf", "behaviour": "ON_PAGE_LOAD"}]))
        self.assertEqual(len(self.puts("/runBehaviour/")), 1)

    def test_set_page_load_actions_refuses_resolve_query(self):
        self.use("RESOLVE_APPROVAL_REQUESTS")
        res = asyncio.run(server.set_page_load_actions(["a1"]))
        self.assertIn("MANUAL", res["results"][0]["error"])
        self.assertEqual(self.puts("/api/v1/actions/a1"), [])

    def test_update_queries_refuses_automatic_for_trigger_query(self):
        self.use("TRIGGER_WORKFLOW")
        res = asyncio.run(server.update_queries([{"query_id": "a1", "run_behaviour": "AUTOMATIC"}]))
        self.assertIn("MANUAL", res[0]["error"])
        self.assertEqual(self.puts("/api/v1/actions/a1"), [])


class AppAutoRunCreateTests(unittest.TestCase):
    def test_create_trigger_query_refuses_page_load(self):
        from tests.test_workflow_app_queries import seed as app_seed
        client = FakeClient(app_seed())
        server.client, server.ready = client, True
        with self.assertRaises(ValueError) as cm:
            asyncio.run(server.create_queries([{"name": "runWf", "run_behaviour": "ON_PAGE_LOAD",
                                                "workflow": {"workflow_id": "wf1", "request_type": "trigger"}}]))
        self.assertIn("MANUAL", str(cm.exception))
        posts = [f for c in client.calls for f in c["fetches"] if f["method"] == "POST" and "/api/v1/actions" in f["url"]]
        self.assertEqual(posts, [])


class ImportTests(unittest.IsolatedAsyncioTestCase):
    """I3: an imported file cannot arm schedules, and replacing a workflow asks first."""

    async def asyncSetUp(self):
        self.ops = patch.object(server, "_workflows", new=AsyncMock()).start()
        self.addCleanup(patch.stopall)

    async def test_import_turns_active_schedules_off(self):
        self.ops.return_value = {"id": "wf5", "name": "zz-imp"}
        out = await server.import_workflow({"exportedWorkflow": {"name": "zz-imp", "schedules": ACTIVE}},
                                           workspace_id="ws1")
        op, args = self.ops.await_args.args[:2]
        self.assertEqual(op, "import")
        sent = json.loads(args["file"])
        self.assertEqual(sent["exportedWorkflow"]["schedules"]["s1"]["state"], "INACTIVE")
        self.assertEqual(out["schedulesTurnedOff"], ["nightly"])

    async def test_import_into_existing_workflow_previews_without_confirm(self):
        self.ops.return_value = {"id": "wf1", "name": "zz-wf", "queries": [], "jsObjects": []}
        out = await server.import_workflow({"exportedWorkflow": {"name": "zz-imp"}}, workflow_id="wf1")
        self.assertEqual(out, {"confirmed": False, "wouldReplace": {"id": "wf1", "name": "zz-wf"}})
        self.assertNotIn("import", [c.args[0] for c in self.ops.await_args_list])

    async def test_import_into_existing_workflow_with_confirm(self):
        self.ops.return_value = {"id": "wf1", "name": "zz-wf"}
        await server.import_workflow({"exportedWorkflow": {"name": "zz-imp"}}, workflow_id="wf1", confirm=True)
        op, args = self.ops.await_args.args[:2]
        self.assertEqual((op, args["target_workflow_id"]), ("import", "wf1"))


class DeployWithSchedulesTests(_WorkflowTestCase):
    """I4: deploying makes the active schedules run the new version."""

    def deploy_seed(self, actions):
        return seed([{"match": "/api/v1/workflows/publish/wf1", "method": "POST", "body": ok(workflow())}],
                    actions=actions, wf=workflow(schedules=ACTIVE))

    def test_deploy_refused_when_active_schedule_would_run_a_write(self):
        self.use(self.deploy_seed((READ_Q, WRITE_Q)))
        out = asyncio.run(server.deploy_workflow("wf1"))
        self.assertTrue(out["blocked"])
        self.assertIn("nightly", out["error"])
        self.assertIn("q_save", out["error"])
        self.assertEqual(self.fetches("POST", "/publish/"), [])

    def test_deploy_with_active_schedule_and_read_only_queries(self):
        self.use(self.deploy_seed((READ_Q,)))
        asyncio.run(server.deploy_workflow("wf1"))
        self.assertEqual(len(self.fetches("POST", "/publish/")), 1)


class UnreadableEntitiesTests(_WorkflowTestCase):
    """I5: queries that cannot be read as a list block the run."""

    def test_run_test_blocked_when_actions_read_is_not_a_list(self):
        self.use(seed([{"match": "/api/v1/actions?workflowId=wf1", "body": ok({})}]))
        out = asyncio.run(server.run_workflow_test("wf1"))
        self.assertTrue(out["blocked"])
        self.assertEqual(self.fetches("POST", "/trigger/"), [])

    def test_info_without_a_query_list_is_blocked(self):
        out = asyncio.run(server._assess_workflow("wf1", info={"id": "wf1", "name": "zz-wf"}))
        self.assertTrue(out["blocked"])


class AvailabilityTests(_WorkflowTestCase):
    """I6: an instance without Workflows, and a request list that cannot be read."""

    def test_list_endpoint_404_means_not_available(self):
        s = seed([{"match": "/api/v1/workflows?workspaceId=ws1", "method": "GET", "status": 404,
                   "body": {"responseMeta": {"status": 404, "success": False, "error": {"message": "Not found"}}}}])
        s["ui"]["users"] = {"featureFlag": {"data": {}}}
        self.use(s)
        out = asyncio.run(server.list_workflows())
        self.assertEqual(out, [{"error": "Workflows are not available on this Appsmith instance",
                                "unavailable": True}])

    def test_resolve_reports_a_request_list_failure(self):
        self.use(seed([{"match": "requireApprovalRequest=true", "status": 500,
                        "body": {"responseMeta": {"status": 500, "success": False, "error": {"message": "boom"}}}}]))
        with self.assertRaises(ValueError) as cm:
            asyncio.run(server.resolve_workflow_request("req1", "Approve"))
        self.assertNotIn("No pending", str(cm.exception))
        self.assertIn("boom", str(cm.exception))


class ExportSecretTests(_WorkflowTestCase):
    """I7: the export never carries the webhook key or other secrets."""

    def test_export_redacts_tokens(self):
        exported = {"exportedWorkflow": {"name": "zz-wf", "token": "tok-123", "tokenGenerated": True,
                                         "settings": {"apiKey": "key-456"}}}
        self.use(seed([{"match": "/api/v1/workflows/export/wf1", "body": exported}]))
        out = asyncio.run(server.export_workflow("wf1"))
        text = json.dumps(out)
        self.assertNotIn("tok-123", text)
        self.assertNotIn("key-456", text)
        self.assertIs(out["exportedWorkflow"]["tokenGenerated"], True)


class NestedWorkflowPolicyTests(unittest.TestCase):
    """I8: approval queries inside a workflow are allowed; a workflow it starts is checked too."""

    def test_assign_request_query_is_allowed(self):
        self.assertTrue(assess_workflow_actions([wf_query("ASSIGN_REQUEST", target="wf1")]).allowed)

    def test_get_requests_query_is_allowed(self):
        self.assertTrue(assess_workflow_actions([wf_query("GET_APPROVAL_REQUESTS", target="wf1")]).allowed)

    def test_trigger_of_an_unchecked_workflow_blocks(self):
        self.assertFalse(assess_workflow_actions([wf_query("TRIGGER_WORKFLOW")]).allowed)

    def test_trigger_of_a_checked_workflow_is_allowed(self):
        self.assertTrue(assess_workflow_actions([wf_query("TRIGGER_WORKFLOW")], checked={"wf2": None}).allowed)

    def test_trigger_of_a_bound_workflow_blocks(self):
        decision = assess_workflow_actions([wf_query("TRIGGER_WORKFLOW", target="{{ data.id }}")],
                                           checked={"{{ data.id }}": None})
        self.assertFalse(decision.allowed)


class NestedWorkflowRunTests(_WorkflowTestCase):
    def test_run_test_blocked_by_a_write_in_the_workflow_it_triggers(self):
        self.use(seed(other_workflow([{**WRITE_Q, "workflowId": "wf2"}]), actions=(READ_Q, wf_query("TRIGGER_WORKFLOW"))))
        out = asyncio.run(server.run_workflow_test("wf1"))
        self.assertTrue(out["blocked"])
        self.assertIn("q_save", out["error"])
        self.assertEqual(self.fetches("POST", "/trigger/"), [])

    def test_trigger_allowed_when_the_workflow_it_triggers_reads_only(self):
        self.use(seed(other_workflow([{**READ_Q, "workflowId": "wf2"}])
                      + [{"match": "/api/v1/workflows/trigger/wf1?workflow-mode=PUBLISHED", "method": "POST",
                          "body": ok({"workflowRunId": "r9"})}],
                      actions=(READ_Q, wf_query("TRIGGER_WORKFLOW"))))
        out = asyncio.run(server.trigger_workflow("wf1"))
        self.assertEqual(out, {"workflowRunId": "r9"})

    def test_workflow_that_triggers_itself_is_checked_once(self):
        self.use(seed([{"match": "/api/v1/workflows/trigger/wf1?workflow-mode=PUBLISHED", "method": "POST",
                        "body": ok({"workflowRunId": "r9"})}],
                      actions=(READ_Q, wf_query("TRIGGER_WORKFLOW", target="wf1"))))
        out = asyncio.run(server.trigger_workflow("wf1"))
        self.assertEqual(out, {"workflowRunId": "r9"})


if __name__ == "__main__":
    unittest.main()
