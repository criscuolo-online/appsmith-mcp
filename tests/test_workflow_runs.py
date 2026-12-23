"""Workflow runs: test run, trigger, history, run detail, terminate — and the read-only policy."""

import asyncio
import unittest
from unittest import mock

from appsmith_mcp import server
from tests.snippet_harness import FakeClient, root_widget

OK = {"responseMeta": {"status": 200, "success": True}}
RUNNING = "WORKFLOW_EXECUTION_STATUS_RUNNING"
COMPLETED = "WORKFLOW_EXECUTION_STATUS_COMPLETED"
FAILED = "WORKFLOW_EXECUTION_STATUS_FAILED"
TERMINATED = "WORKFLOW_EXECUTION_STATUS_TERMINATED"


def ok(data):
    return {**OK, "data": data}


def workflow(**extra):
    return {"id": "wf1", "name": "zz-wf", "workspaceId": "ws1", "mainJsObjectId": "js1",
            "lastDeployedAt": "2026-12-11T10:00:00Z", "modifiedAt": "2026-12-11T10:00:00Z",
            "tokenGenerated": False, **extra}


READ_Q = {"id": "q1", "name": "q_read", "workflowId": "wf1", "pluginId": "mssql", "pluginType": "DB",
          "datasource": {"id": "ds1"}, "actionConfiguration": {"body": "SELECT 1"},
          "updatedAt": "2026-12-11T09:59:00Z"}
WRITE_Q = {"id": "q2", "name": "q_save", "workflowId": "wf1", "pluginId": "mssql", "pluginType": "DB",
           "datasource": {"id": "ds1"}, "actionConfiguration": {"body": "UPDATE t SET a = 1"},
           "updatedAt": "2026-12-11T09:59:00Z"}
MAIN = {"id": "js1", "name": "Main", "workflowId": "wf1", "body": "export default { async executeWorkflow(data) { return 1; } }",
        "updatedAt": "2026-12-11T09:59:00Z"}

DETAIL_DONE = {"workflowStatus": COMPLETED, "activities": [
    {"activityId": "a1", "status": 1, "eventTime": "2026-12-11T10:00:00Z", "description": "Started"},
    {"activityId": "a2", "status": 5, "eventTime": "2026-12-11T10:00:01Z", "description": "console", "result": ["hello", {"n": 1}]},
    {"activityId": "a3", "status": 2, "eventTime": "2026-12-11T10:00:02Z", "description": "Completed", "result": {"total": 3}},
]}


PACKAGES = {"mssql": "mssql-plugin"}


def export_of(draft, published=None, wf_name="zz-wf", main=None):
    """The workflow export: each query's draft (unpublishedAction) and deployed (publishedAction)
    version. A query missing from `draft` is deleted in the draft; missing from `published`, it was
    added after the deploy. By default the deployed version is the draft."""
    published = draft if published is None else published
    drafts, pubs = {a["name"]: a for a in draft}, {a["name"]: a for a in published}
    rows = []
    for name in list(drafts) + [n for n in pubs if n not in drafts]:
        a = drafts.get(name) or pubs[name]
        side = lambda x: {"name": x["name"], "actionConfiguration": x["actionConfiguration"]}
        rows.append({"id": f"{wf_name}_{name}", "pluginType": a.get("pluginType"),
                     "pluginId": a.get("pluginPackageName") or PACKAGES.get(a.get("pluginId"), a.get("pluginId")),
                     "unpublishedAction": side(drafts[name]) if name in drafts
                     else {"name": name, "deletedAt": "2026-12-11T10:30:00Z", "actionConfiguration": {}},
                     "publishedAction": side(pubs[name]) if name in pubs else None})
    body = (main or MAIN)["body"]
    return {"exportedWorkflow": {"name": wf_name}, "actionList": rows,
            "actionCollectionList": [{"id": f"{wf_name}_Main", "unpublishedCollection": {"name": "Main", "body": body},
                                      "publishedCollection": {"name": "Main", "body": body}}]}


def seed(responses, actions=(READ_Q,), wf=None, published=None):
    return {"widgets": {"0": root_widget()},
            "plugins": [{"id": "mssql", "packageName": "mssql-plugin", "type": "DB"}],
            "ui": {"selectedWorkspace": {"workspace": {"id": "ws1"}},
                   "applications": {"currentApplication": {"id": "app1", "workspaceId": "ws1"}},
                   "editor": {"currentPageId": "p1", "loadingStates": {}},
                   "users": {"featureFlag": {"data": {"release_workflows_enabled": True}}}},
            "responses": list(responses) + [
                {"match": "/api/v1/actions?workflowId=wf1", "body": ok(list(actions))},
                {"match": "/api/v1/collections/actions?workflowId=wf1", "body": ok([MAIN])},
                {"match": "/api/v1/workflows/export/wf1", "body": export_of(list(actions), published)},
                {"match": "/api/v1/workflows/wf1", "method": "GET", "body": ok(wf or workflow())},
            ]}


class _WorkflowTestCase(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(server, "WORKFLOW_POLL_S", 0.01)
        patcher.start()
        self.addCleanup(patcher.stop)

    def use(self, s):
        self.client = FakeClient(s)
        server.client = self.client
        server.ready = True

    def fetches(self, method, part):
        return [f for c in self.client.calls for f in c["fetches"] if f["method"] == method and part in f["url"]]


class WorkflowRunTests(_WorkflowTestCase):
    def test_run_test_blocked_by_write_query_makes_no_run_call(self):
        self.use(seed([], actions=(READ_Q, WRITE_Q)))
        out = asyncio.run(server.run_workflow_test("wf1", {"x": 1}))
        self.assertTrue(out["blocked"])
        self.assertFalse(out["ok"])
        self.assertIn("q_save", out["error"])
        self.assertEqual(self.fetches("POST", "/trigger/"), [])

    def test_run_test_blocked_when_entities_cannot_be_read(self):
        s = seed([{"match": "/api/v1/actions?workflowId=wf1", "status": 500,
                   "body": {"responseMeta": {"status": 500, "success": False, "error": {"message": "boom"}}}}])
        self.use(s)
        out = asyncio.run(server.run_workflow_test("wf1"))
        self.assertTrue(out["blocked"])
        self.assertEqual(self.fetches("POST", "/trigger/"), [])

    def test_run_test_returns_logs_and_result(self):
        self.use(seed([
            {"match": "/api/v1/workflows/trigger/wf1?workflow-mode=EDIT", "method": "POST", "body": ok({"workflowRunId": "r1"})},
            {"match": "/runs/r1/activities?workflow-mode=EDIT",
             "bodies": [ok({"workflowStatus": RUNNING, "activities": []}), ok(DETAIL_DONE)]},
        ]))
        out = asyncio.run(server.run_workflow_test("wf1", {"x": 1}, timeout=5))
        self.assertEqual((out["runId"], out["status"]), ("r1", "completed"))
        self.assertEqual(out["result"], {"total": 3})
        self.assertEqual(out["logs"], ["hello", '{"n":1}'])
        self.assertEqual(self.fetches("POST", "/trigger/wf1")[0]["body"], {"x": 1})

    def test_run_test_times_out_as_running(self):
        self.use(seed([
            {"match": "/api/v1/workflows/trigger/wf1?workflow-mode=EDIT", "method": "POST", "body": ok({"workflowRunId": "r1"})},
            {"match": "/runs/r1/activities", "body": ok({"workflowStatus": RUNNING, "activities": []})},
        ]))
        out = asyncio.run(server.run_workflow_test("wf1", timeout=0.05))
        self.assertEqual(out["status"], "running")
        self.assertIn("get_workflow_run", out["note"])

    def test_trigger_requires_deploy(self):
        self.use(seed([], wf=workflow(lastDeployedAt=None)))
        with self.assertRaises(ValueError) as cm:
            asyncio.run(server.trigger_workflow("wf1"))
        self.assertIn("zz-wf is not deployed; deploy it first (deploy_workflow)", str(cm.exception))
        self.assertEqual(self.fetches("POST", "/trigger/"), [])

    def test_trigger_blocked_by_write_query(self):
        self.use(seed([], actions=(WRITE_Q,)))
        out = asyncio.run(server.trigger_workflow("wf1"))
        self.assertTrue(out["blocked"])
        self.assertEqual(self.fetches("POST", "/trigger/"), [])

    def test_trigger_runs_published_version(self):
        self.use(seed([{"match": "/api/v1/workflows/trigger/wf1?workflow-mode=PUBLISHED", "method": "POST",
                        "body": ok({"workflowRunId": "r9"})}]))
        out = asyncio.run(server.trigger_workflow("wf1", {"a": 1}))
        self.assertEqual(out, {"workflowRunId": "r9"})

    def test_list_runs_failed_only_filters(self):
        runs_edit = [{"workflowRunId": "r1", "status": COMPLETED, "startTime": "2026-12-11T10:00:00Z"},
                     {"workflowRunId": "r2", "status": FAILED, "startTime": "2026-12-11T11:00:00Z"}]
        runs_pub = [{"workflowRunId": "r3", "status": FAILED, "startTime": "2026-12-11T12:00:00Z"}]
        self.use(seed([
            {"match": "/api/v1/workflows/wf1/runs?workflow-mode=EDIT", "body": ok({"runs": runs_edit})},
            {"match": "/api/v1/workflows/wf1/runs?workflow-mode=PUBLISHED", "body": ok({"runs": runs_pub})},
        ]))
        out = asyncio.run(server.list_workflow_runs("wf1", failed_only=True))
        self.assertEqual([(r["runId"], r["status"], r["mode"]) for r in out],
                         [("r3", "failed", "PUBLISHED"), ("r2", "failed", "EDIT")])

    def test_get_run_reports_steps_and_logs(self):
        self.use(seed([
            {"match": "/api/v1/workflows/wf1/runs?workflow-mode=EDIT", "body": ok({"runs": [{"workflowRunId": "r1", "status": COMPLETED}]})},
            {"match": "/api/v1/workflows/wf1/runs?workflow-mode=PUBLISHED", "body": ok({"runs": []})},
            {"match": "/runs/r1/activities?workflow-mode=EDIT", "body": ok(DETAIL_DONE)},
        ]))
        out = asyncio.run(server.get_workflow_run("wf1", "r1"))
        self.assertEqual((out["status"], out["mode"]), ("completed", "EDIT"))
        self.assertEqual([s["status"] for s in out["steps"]], ["started", "console", "completed"])
        self.assertEqual(out["logs"], ["hello", '{"n":1}'])

    def test_terminate_confirms_status(self):
        self.use(seed([
            {"match": "/api/v1/workflows/wf1/runs?workflow-mode=EDIT", "body": ok({"runs": []})},
            {"match": "/api/v1/workflows/wf1/runs?workflow-mode=PUBLISHED",
             "body": ok({"runs": [{"workflowRunId": "r5", "status": RUNNING}]})},
            {"match": "/api/v1/workflows/wf1/terminate/r5", "method": "POST", "body": ok(True)},
            {"match": "/runs/r5/activities?workflow-mode=PUBLISHED",
             "body": ok({"workflowStatus": TERMINATED, "activities": []})},
        ]))
        out = asyncio.run(server.terminate_workflow_run("wf1", "r5"))
        self.assertEqual(out, {"runId": "r5", "terminated": True, "status": "terminated"})



def waiting(req_id="req1", resolutions=("Approve", "Reject")):
    """A run paused on an approval request (its last activity asks for a resolution)."""
    return {"workflowStatus": RUNNING, "activities": [
        {"activityId": "a1", "status": 1, "eventTime": "2026-12-11T10:00:00Z", "description": "Started"},
        {"activityId": "a2", "status": 2, "eventTime": "2026-12-11T10:00:05Z", "description": "Request",
         "result": {"postRunAction": {"name": "Resolution"},
                    "response": {"id": req_id, "allowedResolutions": list(resolutions), "requestName": "Refund",
                                 "message": "Approve the refund?", "metadata": {"order": 7}}}},
    ]}


def request_responses(detail_bodies, wf2=False):
    out = [
        {"match": "/api/v1/workflows/wf1/runs?workflow-mode=EDIT", "body": ok({"runs": []})},
        {"match": "/api/v1/workflows/wf1/runs?workflow-mode=PUBLISHED",
         "body": ok({"runs": [{"workflowRunId": "r1", "status": RUNNING, "startTime": "2026-12-11T10:30:00Z"}, {"workflowRunId": "r0", "status": COMPLETED}]})},
        {"match": "/runs/r1/activities?workflow-mode=PUBLISHED", "bodies": detail_bodies},
    ]
    if wf2:
        out += [{"match": "/runs/r7/activities", "body": ok(waiting("req7"))},
                {"match": "/api/v1/workflows/wf2/runs?workflow-mode=EDIT", "body": ok({"runs": [{"workflowRunId": "r7", "status": RUNNING, "startTime": "2026-12-11T10:30:00Z"}]})},
                {"match": "/api/v1/workflows/wf2/runs?workflow-mode=PUBLISHED", "body": ok({"runs": []})}]
    return out


class WorkflowRequestTests(_WorkflowTestCase):
    def test_list_requests_filters_by_workflow(self):
        self.use(seed(request_responses([ok(waiting())], wf2=True)))
        out = asyncio.run(server.list_workflow_requests("wf1"))
        self.assertEqual(out, [{"requestId": "req1", "workflowId": "wf1", "runId": "r1", "mode": "PUBLISHED",
                                "requestName": "Refund", "resolutions": ["Approve", "Reject"],
                                "message": "Approve the refund?", "metadata": {"order": 7},
                                "createdAt": "2026-12-11T10:00:05Z", "runStartedAt": "2026-12-11T10:30:00Z"}])
        self.assertEqual(self.fetches("GET", "/wf2/"), [])

    def test_list_requests_across_workspace(self):
        self.use(seed([{"match": "/api/v1/workflows?workspaceId=ws1&requireApprovalRequest=true",
                        "body": ok([workflow(), workflow(id="wf2", name="zz-two")])}]
                      + request_responses([ok(waiting())], wf2=True)))
        out = asyncio.run(server.list_workflow_requests())
        self.assertEqual(sorted(r["requestId"] for r in out), ["req1", "req7"])

    def test_resolution_must_be_one_of_the_request(self):
        self.use(seed(request_responses([ok(waiting())])))
        with self.assertRaises(ValueError) as cm:
            asyncio.run(server.resolve_workflow_request("req1", "Maybe", workflow_id="wf1"))
        self.assertIn("Approve, Reject", str(cm.exception))
        self.assertEqual(self.fetches("PUT", "/approvalRequest/resolve"), [])

    def test_unknown_request_is_refused(self):
        self.use(seed(request_responses([ok(waiting())])))
        with self.assertRaises(ValueError):
            asyncio.run(server.resolve_workflow_request("nope", "Approve", workflow_id="wf1"))
        self.assertEqual(self.fetches("PUT", "/approvalRequest/resolve"), [])

    def test_resolve_blocked_by_write_query(self):
        self.use(seed(request_responses([ok(waiting())]), actions=(READ_Q, WRITE_Q)))
        out = asyncio.run(server.resolve_workflow_request("req1", "Approve", workflow_id="wf1"))
        self.assertTrue(out["blocked"])
        self.assertEqual(self.fetches("PUT", "/approvalRequest/resolve"), [])

    def test_resolve_confirms_by_reread(self):
        self.use(seed([{"match": "/api/v1/workflows/approvalRequest/resolve", "method": "PUT", "body": ok(True)}]
                      + request_responses([ok(waiting()), ok(DETAIL_DONE)])))
        out = asyncio.run(server.resolve_workflow_request("req1", "Approve", {"note": "ok"}, workflow_id="wf1"))
        self.assertEqual(out, {"requestId": "req1", "resolution": "Approve", "resolved": True, "persisted": True})
        body = self.fetches("PUT", "/approvalRequest/resolve")[0]["body"]
        self.assertEqual((body["requestId"], body["workflowId"], body["resolution"], body["resolutionMetadata"]),
                         ("req1", "wf1", "Approve", {"note": "ok"}))


if __name__ == "__main__":
    unittest.main()
