"""Fixes from the live probe of 11 Dec 2026 (docs/workflows-probe-findings.md (i)): the request types
and form keys the workflow plugin really uses, the deployed version read from the export (times do not
show JS edits or deleted queries), the deploy checked after it, and runs started with an empty answer."""

import asyncio
import json
import unittest
from unittest import mock

from appsmith_mcp import server
from appsmith_mcp.workflow_policy import assess_workflow_actions, nested_workflow_ids
from tests.snippet_harness import FakeClient
from tests.test_workflow_runs import (MAIN, READ_Q, RUNNING, WRITE_Q, DETAIL_DONE, _WorkflowTestCase,
                                      export_of, ok, seed, waiting, workflow)

TRIGGER_PUBLISHED = "/api/v1/workflows/trigger/wf1?workflow-mode=PUBLISHED"
TRIGGER_EDIT = "/api/v1/workflows/trigger/wf1?workflow-mode=EDIT"


def wf_query(request_type, target="wf2", name="wfq", extra=None):
    form = {"workflowId": {"data": target}, "requestType": {"data": request_type}, **(extra or {})}
    return {"id": f"w-{name}", "name": name, "workflowId": "wf1", "pluginType": "INTERNAL",
            "pluginPackageName": "workflow-plugin", "updatedAt": "2026-12-11T09:59:00Z",
            "actionConfiguration": {"formData": form}}


# What a new workflow gets from Appsmith: Main calls this approval query.
APPROVAL_Q = wf_query("APPROVAL_REQUEST", target="wf1", name="approval_request",
                      extra={"requestName": {"data": "approval_request"}, "resolutions": {"data": "Approve, Reject"},
                             "approvers": {"data": ["user:someone@example.com"]}})


class RequestTypeTests(unittest.TestCase):
    """P1/P2: the request types the plugin form offers."""

    def test_new_workflow_approval_request_query_is_allowed(self):
        self.assertTrue(assess_workflow_actions([APPROVAL_Q, READ_Q | {"pluginPackageName": "mssql-plugin"}]).allowed)

    def test_get_requests_query_is_allowed(self):
        self.assertTrue(assess_workflow_actions([wf_query("GET_REQUESTS")]).allowed)

    def test_resolve_requests_of_an_unchecked_workflow_blocks(self):
        self.assertFalse(assess_workflow_actions([wf_query("RESOLVE_REQUESTS")]).allowed)

    def test_resolve_requests_target_is_a_nested_workflow(self):
        self.assertEqual(nested_workflow_ids([wf_query("RESOLVE_REQUESTS", target="wf7")]), ["wf7"])


class AppQueryFormTests(unittest.TestCase):
    """P2: create_queries writes the plugin form's keys."""

    def create(self, spec):
        from tests.test_workflow_app_queries import seed as app_seed
        self.client = FakeClient(app_seed())
        server.client, server.ready = self.client, True
        asyncio.run(server.create_queries([{"name": "wfq", "workflow": {"workflow_id": "wf1", **spec}}]))
        posts = [f for c in self.client.calls for f in c["fetches"]
                 if f["method"] == "POST" and "/api/v1/actions" in f["url"]]
        return posts[0]["body"]["actionConfiguration"]["formData"]

    def test_resolve_query_uses_the_form_keys(self):
        form = self.create({"request_type": "resolve_requests", "request_id": "{{ Table1.selectedRow.id }}",
                            "resolution": "Approve", "metadata": {"note": "ok"}})
        self.assertEqual(form["requestType"], {"data": "RESOLVE_REQUESTS"})
        self.assertEqual(form["requestResolution"], {"data": "Approve"})
        self.assertEqual(json.loads(form["requestResolutionMetadata"]["data"]), {"note": "ok"})
        self.assertEqual(form["requestId"], {"data": "{{ Table1.selectedRow.id }}"})

    def test_get_requests_query_type(self):
        form = self.create({"request_type": "get_requests"})
        self.assertEqual(form["requestType"], {"data": "GET_REQUESTS"})


class DeployedVersionFromExportTests(_WorkflowTestCase):
    """P3: a run of the deployed version is checked against the deployed queries, read from the export."""

    def test_trigger_blocked_by_a_write_still_deployed_after_its_draft_was_deleted(self):
        self.use(seed([], actions=(READ_Q,), published=(READ_Q, WRITE_Q)))
        out = asyncio.run(server.trigger_workflow("wf1"))
        self.assertTrue(out["blocked"])
        self.assertIn("q_save", out["error"])
        self.assertEqual(self.fetches("POST", "/trigger/"), [])

    def test_trigger_allowed_when_only_the_draft_has_a_write(self):
        self.use(seed([{"match": TRIGGER_PUBLISHED, "method": "POST", "body": ok({"workflowRunId": "r9"})}],
                      actions=(READ_Q, WRITE_Q), published=(READ_Q,)))
        out = asyncio.run(server.trigger_workflow("wf1"))
        self.assertEqual(out, {"workflowRunId": "r9"})

    def test_trigger_not_blocked_by_js_without_a_change_time(self):
        s = seed([{"match": TRIGGER_PUBLISHED, "method": "POST", "body": ok({"workflowRunId": "r9"})}])
        s["responses"].insert(0, {"match": "/api/v1/collections/actions?workflowId=wf1",
                                  "body": ok([{k: v for k, v in MAIN.items() if k != "updatedAt"}])})
        self.use(s)
        self.assertEqual(asyncio.run(server.trigger_workflow("wf1")), {"workflowRunId": "r9"})

    def test_trigger_blocked_when_the_deployed_version_cannot_be_read(self):
        self.use(seed([{"match": "/api/v1/workflows/export/wf1", "status": 500,
                        "body": {"responseMeta": {"status": 500, "success": False, "error": {"message": "boom"}}}}]))
        out = asyncio.run(server.trigger_workflow("wf1"))
        self.assertTrue(out["blocked"])
        self.assertIn("deployed version", out["error"])
        self.assertEqual(self.fetches("POST", "/trigger/"), [])

    def test_resolve_of_a_test_run_ignores_js_change_times(self):
        run = {"workflowRunId": "r1", "status": RUNNING, "startTime": "2026-12-11T10:30:00Z"}
        s = seed([
            {"match": "/api/v1/workflows/wf1/runs?workflow-mode=EDIT", "body": ok({"runs": [run]})},
            {"match": "/api/v1/workflows/wf1/runs?workflow-mode=PUBLISHED", "body": ok({"runs": []})},
            {"match": "/runs/r1/activities?workflow-mode=EDIT", "body": ok(waiting())},
            {"match": "/api/v1/workflows/approvalRequest/resolve", "method": "PUT", "body": ok(True)},
        ])
        s["responses"].insert(0, {"match": "/api/v1/collections/actions?workflowId=wf1",
                                  "body": ok([{k: v for k, v in MAIN.items() if k != "updatedAt"}])})
        self.use(s)
        out = asyncio.run(server.resolve_workflow_request("req1", "Approve", workflow_id="wf1"))
        self.assertNotIn("blocked", out)
        self.assertEqual(len(self.fetches("PUT", "/approvalRequest/resolve")), 1)


class DeployCheckTests(_WorkflowTestCase):
    """P4: a deploy right after a save can publish the old version; it is checked and redone once."""

    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(server, "WORKFLOW_DEPLOY_RETRY_S", 0.01)
        patcher.start()
        self.addCleanup(patcher.stop)

    def stale(self):
        exp = export_of([READ_Q])
        exp["actionCollectionList"][0]["publishedCollection"]["body"] = "export default { old }"
        return exp

    def deploy_seed(self, exports):
        return seed([{"match": "/api/v1/workflows/publish/wf1", "method": "POST", "body": ok(workflow())},
                     {"match": "/api/v1/workflows/wf1", "method": "GET",
                      "bodies": [ok(workflow()), ok(workflow()), ok(workflow(lastDeployedAt="2026-12-11T12:00:00Z"))]},
                     {"match": "/api/v1/workflows/export/wf1", "bodies": exports}])

    def test_deploy_is_redone_when_the_export_shows_an_old_version(self):
        self.use(self.deploy_seed([self.stale(), export_of([READ_Q])]))
        out = asyncio.run(server.deploy_workflow("wf1"))
        self.assertIs(out["upToDate"], True)
        self.assertEqual(len(self.fetches("POST", "/publish/wf1")), 2)

    def test_deploy_reports_a_version_that_stays_old(self):
        self.use(self.deploy_seed([self.stale()]))
        out = asyncio.run(server.deploy_workflow("wf1"))
        self.assertIs(out["upToDate"], False)
        self.assertIn("Main", out["differs"])
        self.assertIn("warning", out)
        self.assertEqual(len(self.fetches("POST", "/publish/wf1")), 2)

    def test_deploy_of_the_current_draft_is_done_once(self):
        self.use(self.deploy_seed([export_of([READ_Q])]))
        out = asyncio.run(server.deploy_workflow("wf1"))
        self.assertIs(out["upToDate"], True)
        self.assertEqual(len(self.fetches("POST", "/publish/wf1")), 1)


class EmptyRunAnswerTests(_WorkflowTestCase):
    """P5: Appsmith starts the run but answers 200 with an empty body (no run id)."""

    def test_trigger_reports_a_started_run_without_an_id(self):
        self.use(seed([{"match": TRIGGER_PUBLISHED, "method": "POST", "raw": ""}]))
        out = asyncio.run(server.trigger_workflow("wf1"))
        self.assertIs(out["started"], True)
        self.assertIsNone(out["workflowRunId"])
        self.assertIn("list_workflow_runs", out["note"])

    def test_run_test_follows_the_new_run_from_the_history(self):
        new = {"workflowRunId": "r5", "status": RUNNING, "startTime": "2026-12-11T10:00:00Z"}
        self.use(seed([
            {"match": TRIGGER_EDIT, "method": "POST", "raw": ""},
            {"match": "/api/v1/workflows/wf1/runs?workflow-mode=EDIT",
             "bodies": [ok({"runs": []}), ok({"runs": [new]})]},
            {"match": "/api/v1/workflows/wf1/runs?workflow-mode=PUBLISHED", "body": ok({"runs": []})},
            {"match": "/runs/r5/activities?workflow-mode=EDIT", "body": ok(DETAIL_DONE)},
        ]))
        out = asyncio.run(server.run_workflow_test("wf1", timeout=5))
        self.assertEqual((out["runId"], out["status"]), ("r5", "completed"))

    def test_run_test_without_a_run_in_the_history_reports_started(self):
        self.use(seed([
            {"match": TRIGGER_EDIT, "method": "POST", "raw": ""},
            {"match": "/api/v1/workflows/wf1/runs?workflow-mode=", "body": ok({"runs": []})},
        ]))
        out = asyncio.run(server.run_workflow_test("wf1", timeout=0.05))
        self.assertEqual(out["status"], "started")
        self.assertIsNone(out["runId"])
        self.assertIn("list_workflow_runs", out["note"])


if __name__ == "__main__":
    unittest.main()
