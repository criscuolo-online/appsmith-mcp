import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from appsmith_mcp import server


class ServerExecutionGuardTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.ensure_ready = patch.object(server, "ensure_ready", new=AsyncMock())
        self.run_snippet = patch.object(
            server.client, "run_snippet", new=AsyncMock()
        )
        self.ensure_ready.start()
        self.run_snippet_mock = self.run_snippet.start()

    async def asyncTearDown(self):
        self.run_snippet.stop()
        self.ensure_ready.stop()

    async def test_execute_queries_runs_only_actions_approved_as_read_only(self):
        actions = [
            {
                "id": "write-query",
                "name": "Apagar_cliente",
                "pluginPackageName": "mssql-plugin",
                "actionConfiguration": {"body": "DELETE FROM clientes"},
            },
            {
                "id": "read-query",
                "name": "Consultar_clientes",
                "pluginPackageName": "mssql-plugin",
                "actionConfiguration": {"body": "SELECT * FROM clientes"},
            },
        ]
        read_result = {
            "id": "read-query",
            "name": "Consultar_clientes",
            "ok": True,
            "body": [{"id": 1}],
        }
        self.run_snippet_mock.side_effect = [actions, [read_result]]

        result = await server.execute_queries(["write-query", "read-query"])

        self.assertEqual(result[0]["id"], "write-query")
        self.assertFalse(result[0]["ok"])
        self.assertTrue(result[0]["blocked"])
        self.assertIn("read-only policy", result[0]["error"])
        self.assertEqual(result[1], read_result)
        self.assertEqual(self.run_snippet_mock.await_count, 2)
        execution_call = self.run_snippet_mock.await_args_list[1]
        self.assertEqual(
            execution_call.kwargs["json_constants"]["ACTION_IDS"],
            ["read-query"],
        )

    async def test_execute_queries_does_not_dispatch_when_every_action_is_blocked(self):
        self.run_snippet_mock.return_value = [
            {
                "id": "write-query",
                "name": "Atualizar_cliente",
                "pluginPackageName": "mssql-plugin",
                "actionConfiguration": {"body": "UPDATE clientes SET ativo = 1"},
            }
        ]

        result = await server.execute_queries(["write-query"], resolve_bindings=False)

        self.assertEqual(len(result), 1)
        self.assertTrue(result[0]["blocked"])
        self.assertEqual(self.run_snippet_mock.await_count, 1)

    async def test_execute_js_functions_is_blocked_without_touching_browser(self):
        result = await server.execute_js_functions(
            [{"js_object_id": "js-1", "function_name": "executar"}]
        )

        self.assertEqual(
            result,
            [
                {
                    "jsObjectId": "js-1",
                    "functionName": "executar",
                    "ok": False,
                    "blocked": True,
                    "error": (
                        "Execution blocked: JavaScript functions can have side effects."
                    ),
                }
            ],
        )
        self.run_snippet_mock.assert_not_awaited()

    async def test_run_command_is_blocked_without_touching_browser(self):
        result = await server.run_command("fetch('/api/v1/actions/execute')")

        self.assertEqual(
            result,
            {
                "ok": False,
                "blocked": True,
                "error": (
                    "Execution blocked: arbitrary JavaScript could bypass "
                    "the read-only policy."
                ),
            },
        )
        self.run_snippet_mock.assert_not_awaited()

    async def test_create_queries_adds_binding_paths_before_browser_call(self):
        self.run_snippet_mock.return_value = [{"id": "query-1"}]

        await server.create_queries(
            [
                {
                    "name": "Buscar_cliente",
                    "datasource_id": "ds-1",
                    "action_config": {
                        "path": "/clientes/{{ appsmith.store.id }}",
                        "headers": [
                            {
                                "key": "Authorization",
                                "value": "Bearer {{ appsmith.store.access_token }}",
                            }
                        ],
                    },
                }
            ]
        )

        sent = self.run_snippet_mock.await_args.kwargs["json_constants"]["QUERIES"]
        self.assertEqual(
            sent[0]["dynamic_binding_paths"],
            [{"key": "path"}, {"key": "headers[0].value"}],
        )

    async def test_create_queries_rejects_literal_secret_before_browser_call(self):
        with self.assertRaisesRegex(ValueError, "sensitive header"):
            await server.create_queries(
                [
                    {
                        "name": "Insegura",
                        "datasource_id": "ds-1",
                        "action_config": {
                            "headers": [
                                {"key": "Authorization", "value": "Bearer segredo"}
                            ]
                        },
                    }
                ]
            )

        self.run_snippet_mock.assert_not_awaited()

    async def test_update_queries_sends_only_the_patch(self):
        # The browser merges it into the stored configuration (tests/test_write_integrity.py): the
        # copy the tools read has its secrets replaced and must never be written back.
        self.run_snippet_mock.return_value = [{"id": "query-1"}]
        patch = {"body": "{{ JSON.stringify(inp.text) }}"}

        await server.update_queries([{"query_id": "query-1", "action_config": patch}])

        self.run_snippet_mock.assert_awaited_once()
        sent = self.run_snippet_mock.await_args.kwargs["json_constants"]["UPDATES"]
        self.assertEqual(sent, [{"query_id": "query-1", "action_config": patch}])

    async def test_get_store_uses_read_only_inspection_snippet(self):
        self.run_snippet_mock.return_value = {"store": {"filial": "001"}}

        result = await server.get_store(["filial"])

        self.assertEqual(result, {"store": {"filial": "001"}})
        self.assertEqual(
            self.run_snippet_mock.await_args.kwargs["json_constants"],
            {"MODE": "get_store", "ARG": {"keys": ["filial"]}},
        )

    async def test_eval_value_uses_read_only_inspection_snippet(self):
        self.run_snippet_mock.return_value = [{"found": True, "value": 7}]

        result = await server.eval_value("Tabela1.selectedRow.id")

        self.assertTrue(result["found"])
        self.assertEqual(
            self.run_snippet_mock.await_args.kwargs["json_constants"],
            {
                "MODE": "eval_value",
                "ARG": {"paths": ["Tabela1.selectedRow.id"]},
            },
        )

    async def test_eval_value_reads_a_list_in_one_call(self):
        self.run_snippet_mock.return_value = [{"found": True, "value": 7}, {"found": False}]

        self.assertEqual(await server.eval_value(["a.b", "c.d"]), {"a.b": 7, "c.d": None})
        self.run_snippet_mock.assert_awaited_once()

    async def test_list_children_uses_read_only_inspection_snippet(self):
        self.run_snippet_mock.return_value = [{"id": "child-1"}]

        result = await server.list_children("modal-1")

        self.assertEqual(result, [{"id": "child-1"}])
        self.assertEqual(
            self.run_snippet_mock.await_args.kwargs["json_constants"],
            {"MODE": "list_children", "ARG": {"parent_id": "modal-1"}},
        )

    async def test_get_datasource_uses_masked_read_only_inspection_snippet(self):
        self.run_snippet_mock.return_value = {
            "id": "ds-1",
            "environments": [
                {"datasourceConfiguration": {"password": "[REDACTED]"}}
            ],
        }

        result = await server.get_datasource("ds-1")

        self.assertEqual(
            result["environments"][0]["datasourceConfiguration"]["password"],
            "[REDACTED]",
        )
        self.assertEqual(
            self.run_snippet_mock.await_args.kwargs["json_constants"],
            {
                "MODE": "get_datasource",
                "ARG": {"datasource_id": "ds-1"},
            },
        )


if __name__ == "__main__":
    unittest.main()
