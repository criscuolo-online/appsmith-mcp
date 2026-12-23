"""create_app picks the layout system: fixed (default) or responsive (Anvil)."""

import asyncio
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from appsmith_mcp import server  # noqa: E402
from tests.snippet_harness import FakeClient, root_widget  # noqa: E402


def _app(app_id, positioning=None, name="zz-probe"):
    app = {"id": app_id, "name": name}
    if positioning is not None:
        app["applicationDetail"] = {"appPositioning": {"type": positioning}}
    return app


def _seed(created_positioning=None, created=True, **extra):
    seed = {"widgets": {"0": root_widget()}}
    if created:
        seed["createdApp"] = _app("new1", created_positioning)
    seed.update(extra)
    return seed


def _workspace_apps(*names):
    """REST answer of /api/v1/applications/home for the duplicate-name pre-check."""
    return [{"match": "/api/v1/applications/home", "body": {
        "responseMeta": {"status": 200, "success": True},
        "data": [{"id": f"old{i}", "name": n} for i, n in enumerate(names)]}}]


def _create_payloads(client):
    return [a["payload"] for c in client.calls for a in c["dispatched"]
            if a["type"] == "CREATE_APPLICATION_INIT"]


class CreateAppLayoutTests(unittest.TestCase):
    def setUp(self):
        self._client = server.client
        patcher = patch.object(server, "ensure_ready", new=AsyncMock())
        patcher.start()
        self.addCleanup(patcher.stop)
        self._timeout(2000)

    def _timeout(self, ms):
        timeout = patch.object(server, "CREATE_APP_CONFIRM_MS", ms)
        timeout.start()
        self.addCleanup(timeout.stop)

    def tearDown(self):
        server.client = self._client

    def _create(self, seed, **kwargs):
        server.client = FakeClient(seed)
        result = asyncio.run(server.create_app(name="zz-probe", workspace_id="w1", **kwargs))
        return server.client, result

    def test_create_app_responsive_payload(self):
        client, result = self._create(_seed("ANVIL"), layout="responsive")
        payloads = _create_payloads(client)
        self.assertEqual(len(payloads), 1)
        self.assertEqual(payloads[0]["layoutSystemType"], "ANVIL")
        self.assertNotIn("error", result)
        self.assertTrue(result["confirmed"])
        self.assertEqual(result["appId"], "new1")
        self.assertEqual(result["layoutSystem"], "ANVIL")

    def test_create_app_default_fixed(self):
        client, result = self._create(_seed())
        payloads = _create_payloads(client)
        self.assertEqual(len(payloads), 1)
        self.assertNotIn("layoutSystemType", payloads[0])
        # Unchanged result shape for the fixed path.
        self.assertEqual(result, {"dispatched": True, "workspaceId": "w1", "name": "zz-probe"})

    def test_create_app_fixed_does_not_wait(self):
        # The editor never opens the app; the fixed path must still return at once.
        self._timeout(30000)
        start = time.monotonic()
        client, result = self._create(_seed(created=False))
        self.assertLess(time.monotonic() - start, 10)
        self.assertEqual(result, {"dispatched": True, "workspaceId": "w1", "name": "zz-probe"})
        self.assertEqual(len(_create_payloads(client)), 1)

    def test_create_app_rejects_unknown_layout(self):
        server.client = FakeClient(_seed())
        with self.assertRaises(ValueError) as ctx:
            asyncio.run(server.create_app(name="zz-probe", workspace_id="w1", layout="auto"))
        self.assertIn("fixed", str(ctx.exception))
        self.assertIn("responsive", str(ctx.exception))
        self.assertEqual(server.client.calls, [])

    def test_create_app_responsive_not_offered(self):
        _, result = self._create(_seed("FIXED"), layout="responsive")
        self.assertEqual(result["error"], "this instance does not offer responsive applications")
        self.assertEqual(result["appId"], "new1")
        self.assertEqual(result["layoutSystem"], "FIXED")

    def test_create_app_responsive_unconfirmed(self):
        self._timeout(300)
        client, result = self._create(_seed(created=False), layout="responsive")
        self.assertEqual(len(_create_payloads(client)), 1)
        self.assertFalse(result["confirmed"])
        self.assertIn("could not confirm", result["error"])
        self.assertNotIn("appId", result)

    def test_create_app_responsive_create_error(self):
        _, result = self._create(_seed(created=False, createError="Could not create application"),
                                 layout="responsive")
        self.assertFalse(result["confirmed"])
        self.assertIn("could not create the application", result["error"])

    def test_create_app_responsive_refuses_taken_name(self):
        client, result = self._create(_seed("ANVIL", responses=_workspace_apps("other", "zz-probe")),
                                      layout="responsive")
        self.assertEqual(_create_payloads(client), [])
        self.assertFalse(result["dispatched"])
        self.assertIn("already exists", result["error"])

    def test_create_app_confirms_the_created_app_not_the_open_one(self):
        # The editor shows another app with the same name; only the app the create saga
        # added to applicationList counts. (R11: an editor left on another app is not success,
        # see CreateAppOpensEditorTests.)
        seed = _seed("ANVIL", openedApp=_app("someOtherApp", "FIXED"))
        _, result = self._create(seed, layout="responsive")
        self.assertEqual(result["appId"], "new1")
        self.assertEqual(result["layoutSystem"], "ANVIL")
        self.assertFalse(result["editorLoaded"])
        self.assertIn("could not confirm that the editor opened the new app", result["error"])

    def test_create_app_layout_from_editor_when_create_payload_lacks_it(self):
        # The created entry has no applicationDetail: read it once the editor opens that id.
        seed = _seed(None, openedApp=_app("new1", "ANVIL"))
        _, result = self._create(seed, layout="responsive")
        self.assertEqual(result["appId"], "new1")
        self.assertEqual(result["layoutSystem"], "ANVIL")


def _routable(app_id, positioning="ANVIL", name="zz-probe"):
    """A created app as the create API returns it: slug and pages, so its editor URL is known."""
    return {**_app(app_id, positioning, name), "slug": name,
            "pages": [{"id": "pg1", "baseId": "pg1", "isDefault": True, "slug": "page1"}]}


class CreateAppOpensEditorTests(unittest.TestCase):
    """R11: create_app(layout="responsive") only succeeds once the editor holds the new app."""

    def setUp(self):
        self._client = server.client
        for name, value in (("ensure_ready", AsyncMock()), ("CREATE_APP_CONFIRM_MS", 3000),
                            ("CREATE_APP_EDITOR_MS", 300), ("LAYOUT_LOAD_WAIT_MS", 400)):
            patcher = patch.object(server, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def tearDown(self):
        server.client = self._client

    def _create(self, seed):
        server.client = FakeClient(seed)
        result = asyncio.run(server.create_app(name="zz-probe", workspace_id="w1", layout="responsive"))
        return server.client, result

    def test_editor_opened_the_new_app(self):
        client, result = self._create(_seed(createdApp=_routable("new1")))
        self.assertNotIn("error", result)
        self.assertTrue(result["editorLoaded"])
        self.assertNotIn("editorReopened", result)
        self.assertEqual(client.navigations, [])

    def test_stale_editor_is_reopened_on_the_new_app(self):
        # The live case: created from a deleted app's editor, the store never loads the new app
        # (no current application) although the URL moved on. Open the new app's editor URL.
        created = _routable("new1")
        seed = _seed(createdApp=created, editorStaysStale=True,
                     afterNavigate={"ui": {"applications": {"currentApplication": created}}})
        client, result = self._create(seed)
        self.assertEqual(client.navigations, ["http://appsmith/app/zz-probe/page1-pg1/edit"])
        self.assertNotIn("error", result)
        self.assertTrue(result["editorLoaded"])
        self.assertTrue(result["editorReopened"])
        self.assertEqual(result["appId"], "new1")

    def test_editor_never_opens_the_new_app(self):
        seed = _seed(createdApp=_routable("new1"), editorStaysStale=True)
        client, result = self._create(seed)
        self.assertEqual(len(client.navigations), 1)
        self.assertFalse(result["editorLoaded"])
        self.assertIn("could not confirm", result["error"])
        self.assertEqual(result["appId"], "new1")

    def test_reopen_failure_is_reported_not_raised(self):
        # Opening the editor URL itself fails (e.g. the browser dropped): the app exists, so
        # the result keeps its id and says so instead of raising.
        server.client = FakeClient(_seed(createdApp=_routable("new1"), editorStaysStale=True))

        async def broken_navigate(url):
            raise ConnectionError("not connected to Firefox")
        server.client.navigate = broken_navigate
        result = asyncio.run(server.create_app(name="zz-probe", workspace_id="w1", layout="responsive"))
        self.assertEqual(result["appId"], "new1")
        self.assertFalse(result["editorLoaded"])
        self.assertIn("could not confirm", result["error"])
        self.assertIn("not connected", result["editorReopenError"])

    def test_editor_on_another_app_is_not_the_new_app(self):
        # The editor opened some other app: that is not success.
        seed = _seed(createdApp=_routable("new1"), openedApp=_app("someOtherApp", "ANVIL"))
        client, result = self._create(seed)
        self.assertEqual(len(client.navigations), 1)
        self.assertIn("could not confirm", result["error"])


if __name__ == "__main__":
    unittest.main()
