import json
import subprocess
import unittest

from appsmith_mcp.snippets import INSPECT_STATE_JS


STATE = {
    "entities": {
        "canvasWidgets": {
            "modal-1": {
                "widgetId": "modal-1",
                "widgetName": "ModalFotos",
                "type": "MODAL_WIDGET",
                "parentId": "0",
            },
            "canvas-1": {
                "widgetId": "canvas-1",
                "widgetName": "CanvasModalFotos",
                "type": "CANVAS_WIDGET",
                "parentId": "modal-1",
                "topRow": 0,
                "leftColumn": 0,
            },
            "text-1": {
                "widgetId": "text-1",
                "widgetName": "Titulo",
                "type": "TEXT_WIDGET",
                "parentId": "canvas-1",
            },
        },
        "datasources": {
            "list": [
                {
                    "id": "ds-1",
                    "name": "Banco",
                    "pluginId": "plugin-1",
                    "workspaceId": "ws-1",
                    "datasourceStorages": {
                        "env-1": {
                            "environmentId": "env-1",
                            "datasourceConfiguration": {
                                "authentication": {
                                    "username": "app",
                                    "password": "real-password",
                                },
                                "headers": [
                                    {
                                        "key": "Authorization",
                                        "value": "Bearer segredo-real",
                                    }
                                ],
                            },
                        }
                    },
                }
            ]
        },
    },
    "evaluations": {
        "tree": {
            "appsmith": {
                "store": {"filial": "001", "access_token": "token-real"},
                "secrets": {
                    "openaiApiKey": "k", "db_pwd": "k", "setCookie": "k", "awsCredentials": {"id": "k"},
                    "session": "eyJhbGciOi.eyJzdWIi.c2ln", "header": "Bearer abcdefghij0123456789",
                    "url": "postgres://app:k@host/db",
                    "refresh_token": None, "hasSecret": True, "password": "",
                    "label": "Bearer da conta", "tokenLabel": "Token inválido", "sort_keys": "k",
                },
            },
            "Tabela1": {"selectedRow": {"id": 7}},
        }
    },
}


def inspect(mode: str, argument=None):
    script = f"""
global.MODE = {json.dumps(mode)};
global.ARG = {json.dumps(argument)};
global.window = {{ __store: {{ getState: () => ({json.dumps(STATE)}) }} }};
const result = eval({json.dumps(INSPECT_STATE_JS)});
process.stdout.write(JSON.stringify(result));
"""
    completed = subprocess.run(
        ["node", "-e", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    if completed.returncode:
        raise AssertionError(completed.stderr)
    return json.loads(completed.stdout)


class InspectStateSnippetTests(unittest.TestCase):
    def test_get_store_filters_keys_and_redacts_tokens(self):
        result = inspect("get_store", {"keys": ["filial", "access_token"]})

        self.assertEqual(
            result,
            {"store": {"filial": "001", "access_token": "[REDACTED]"}},
        )

    def test_eval_value_resolves_path_without_evaluating_code(self):
        result = inspect("eval_value", {"paths": ["Tabela1.selectedRow.id"]})[0]
        secret = inspect("eval_value", {"paths": ["appsmith.store.access_token"]})[0]

        self.assertEqual(
            result,
            {"path": "Tabela1.selectedRow.id", "found": True, "value": 7},
        )
        self.assertEqual(secret["value"], "[REDACTED]")

    def test_secrets_are_hidden_by_name_and_by_shape(self):
        value = inspect("eval_value", {"paths": ["appsmith.secrets"]})[0]["value"]

        hidden = {"openaiApiKey", "db_pwd", "setCookie", "awsCredentials", "session", "header"}
        self.assertEqual({k for k, v in value.items() if v == "[REDACTED]"}, hidden)
        self.assertEqual(value["url"], "postgres://app:[REDACTED]@host/db")
        self.assertEqual([value[k] for k in ("refresh_token", "hasSecret", "password")], [None, True, ""])
        self.assertEqual([value[k] for k in ("label", "tokenLabel", "sort_keys")],
                         ["Bearer da conta", "Token inválido", "k"])

    def test_list_children_returns_only_direct_children(self):
        result = inspect("list_children", {"parent_id": "modal-1"})

        self.assertEqual([item["id"] for item in result], ["canvas-1"])

    def test_get_datasource_returns_effective_config_with_secrets_redacted(self):
        result = inspect("get_datasource", {"datasource_id": "ds-1"})

        config = result["environments"][0]["datasourceConfiguration"]
        self.assertEqual(config["authentication"]["username"], "app")
        self.assertEqual(config["authentication"]["password"], "[REDACTED]")
        self.assertEqual(config["headers"][0]["value"], "[REDACTED]")


if __name__ == "__main__":
    unittest.main()
