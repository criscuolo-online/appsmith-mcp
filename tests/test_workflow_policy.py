"""Workflow execution policy: a workflow runs only when every query it holds is read-only."""

import unittest

from appsmith_mcp.workflow_policy import WORKFLOW_PLUGIN_PACKAGES, assess_workflow_actions


def sql(name, body, action_id=None):
    return {"id": action_id or name, "name": name, "pluginType": "DB",
            "pluginPackageName": "mssql-plugin", "actionConfiguration": {"body": body}}


class WorkflowPolicyTests(unittest.TestCase):
    def test_read_only_queries_allow_workflow(self):
        decision = assess_workflow_actions([sql("q_a", "SELECT 1"), sql("q_b", "SELECT nome FROM t")])
        self.assertIs(decision.allowed, True)
        self.assertEqual(decision.blocking, [])
        self.assertEqual(decision.message, "")

    def test_write_query_blocks_workflow(self):
        decision = assess_workflow_actions([sql("q_read", "SELECT 1"),
                                            sql("q_save", "INSERT INTO t VALUES (1)")])
        self.assertIs(decision.allowed, False)
        self.assertEqual([b["name"] for b in decision.blocking], ["q_save"])
        self.assertIn("q_save", decision.message)
        self.assertIn("read-only", decision.message)

    def test_js_only_workflow_is_allowed(self):
        decision = assess_workflow_actions([{"id": "js1", "name": "Main", "pluginType": "JS"}])
        self.assertIs(decision.allowed, True)

    def test_action_without_configuration_blocks(self):
        decision = assess_workflow_actions([{"id": "q1", "name": "q_broken", "pluginType": "DB",
                                             "pluginPackageName": "mssql-plugin"}])
        self.assertIs(decision.allowed, False)
        self.assertEqual([b["name"] for b in decision.blocking], ["q_broken"])

    def test_nested_workflow_call_blocks(self):
        plugin = next(iter(WORKFLOW_PLUGIN_PACKAGES))
        decision = assess_workflow_actions([{"id": "q1", "name": "q_other", "pluginType": "API",
                                             "pluginPackageName": plugin,
                                             "actionConfiguration": {"body": ""}}])
        self.assertIs(decision.allowed, False)
        self.assertIn("another workflow", decision.blocking[0]["reason"])

    def test_several_blocking_queries_are_all_named(self):
        decision = assess_workflow_actions([sql("q_one", "DELETE FROM t"), sql("q_two", "UPDATE t SET a=1")])
        self.assertEqual([b["name"] for b in decision.blocking], ["q_one", "q_two"])
        self.assertIn("q_one, q_two", decision.message)


if __name__ == "__main__":
    unittest.main()
