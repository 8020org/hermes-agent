from __future__ import annotations

import os
import unittest
from unittest.mock import patch

from ex_app.lib import main


class FakeNextcloud:
    def __init__(self, listeners=None):
        self.listeners = listeners or []
        self.calls = []

    async def ocs(self, method, path, **kwargs):
        self.calls.append((method, path, kwargs))
        if method == "GET":
            return self.listeners
        return {"id": 123}


class WebhookRegistrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_lifespan_maps_one_sdk_enabled_handler(self):
        original_routes = list(main.APP.router.routes)
        try:
            async with main.lifespan(main.APP):
                enabled_routes = [
                    route
                    for route in main.APP.router.routes
                    if getattr(route, "path", None) == "/enabled"
                ]
                self.assertEqual(1, len(enabled_routes))
        finally:
            main.APP.router.routes[:] = original_routes

    async def test_creates_app_owned_native_file_hooks(self):
        nc = FakeNextcloud()
        with patch.dict(os.environ, {"NEXTCLOUD_8020_AUTOMATION_OWNER": "georg"}):
            await main._reconcile_files_webhooks(nc)

        creates = [call for call in nc.calls if call[0] == "POST"]
        self.assertEqual(2, len(creates))
        self.assertEqual(set(main._FILES_WEBHOOK_EVENTS), {call[2]["json"]["event"] for call in creates})
        for _, path, kwargs in creates:
            self.assertEqual("/ocs/v2.php/apps/webhook_listeners/api/v1/webhooks", path)
            self.assertEqual("/events/files", kwargs["json"]["uri"])
            self.assertEqual("georg", kwargs["json"]["userIdFilter"])
            self.assertEqual(
                {"event.node.path": r"/^\/georg\/files\/8020\/Eingang\//"},
                kwargs["json"]["eventFilter"],
            )

    async def test_exact_existing_hooks_make_reconciliation_idempotent(self):
        event_filter = {"event.node.path": r"/^\/georg\/files\/8020\/Eingang\//"}
        listeners = [
            {
                "id": index,
                "appId": main.APP_ID,
                "httpMethod": "POST",
                "uri": "/events/files",
                "event": event,
                "eventFilter": event_filter,
                "userIdFilter": "georg",
            }
            for index, event in enumerate(main._FILES_WEBHOOK_EVENTS, start=1)
        ]
        nc = FakeNextcloud(listeners)
        with patch.dict(os.environ, {"NEXTCLOUD_8020_AUTOMATION_OWNER": "georg"}):
            await main._reconcile_files_webhooks(nc)
        self.assertEqual(["GET"], [call[0] for call in nc.calls])

    async def test_rejects_missing_or_invalid_owner(self):
        nc = FakeNextcloud()
        with patch.dict(os.environ, {"NEXTCLOUD_8020_AUTOMATION_OWNER": "bad/user"}):
            with self.assertRaises(RuntimeError):
                await main._reconcile_files_webhooks(nc)
        self.assertEqual([], nc.calls)


if __name__ == "__main__":
    unittest.main()
