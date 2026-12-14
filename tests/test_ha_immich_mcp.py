import json
import threading
import unittest
import urllib.request

from mcp_server.ha_immich_mcp import (
    BridgeConfig,
    HAImmichBridge,
    MCPServerDispatcher,
    create_http_server,
)


def make_mock_http():
    def _mock(url, method="GET", headers=None, payload=None, timeout=12):
        if url.endswith("/api/config"):
            return 200, {}, {
                "location_name": "Studio Lab",
                "version": "2026.12.1",
                "state": "RUNNING",
                "time_zone": "America/Los_Angeles",
                "components": ["mcp_server", "frigate", "matter"],
            }
        if url.endswith("/api/states"):
            return 200, {}, [
                {"entity_id": "light.hall", "state": "on", "attributes": {"friendly_name": "Hall Light"}, "last_changed": "2026-12-13T10:00:00Z"},
                {"entity_id": "light.studio_main", "state": "off", "attributes": {"friendly_name": "Studio Main"}, "last_changed": "2026-12-13T09:00:00Z"},
                {"entity_id": "sensor.ups_load", "state": "22", "attributes": {"friendly_name": "UPS Load", "unit_of_measurement": "%"}, "last_changed": "2026-12-13T10:05:00Z"},
                {"entity_id": "update.core", "state": "off", "attributes": {"friendly_name": "HA Core Update"}, "last_changed": "2026-12-13T08:00:00Z"},
            ]
        if url.endswith("/api/mcp") and method == "POST":
            rpc_method = (payload or {}).get("method")
            if rpc_method == "initialize":
                return 200, {"mcp-session-id": "sess-ha-1"}, {"jsonrpc": "2.0", "id": 1, "result": {"serverInfo": {"name": "Home Assistant", "version": "2026.12.1"}}}
            if rpc_method == "notifications/initialized":
                return 202, {}, {}
            if rpc_method == "tools/list":
                return 200, {}, {"jsonrpc": "2.0", "id": 2, "result": {"tools": [{"name": "homeassistant__GetLiveContext", "description": "Live HA context"}]}}
            if rpc_method == "tools/call":
                return 200, {}, {"jsonrpc": "2.0", "id": 2, "result": {"content": [{"type": "text", "text": "Hall Light: on"}]}}
        if "/api/services/" in url and method == "POST":
            return 200, {}, [{"entity_id": "light.hall", "state": "off"}]
        if url.endswith("/api/version"):
            return 200, {}, {"raw": "0.18.4"}
        if url.endswith("/api/stats"):
            return 200, {}, {
                "service": {"uptime": 86400},
                "cameras": {"cam_front": {"camera_fps": 5.0, "detection_fps": 1.2, "process_fps": 5.0}},
                "detectors": {"cpu1": {"inference_speed": 18.4}},
            }
        if "/api/events?" in url:
            return 200, {}, [
                {
                    "id": "ev-1",
                    "camera": "cam_front",
                    "label": "person",
                    "sub_label": ["Max", 0.94],
                    "start_time": 1797200000,
                    "zones": ["entrance"],
                    "has_snapshot": True,
                    "data": {"description": "Max entered the studio carrying coffee."},
                }
            ]
        if url.endswith("/local/ai_vision/latest_digest.json"):
            return 200, {}, {
                "updated_at": "2026-12-13 15:30:00",
                "total_24h": 14,
                "total_7d": 88,
                "max_24h": 9,
                "sarah_24h": 4,
                "unknown_24h": 1,
            }
        if url.endswith("/api/server/ping"):
            return 200, {}, {"res": "pong"}
        if url.endswith("/api/server/version"):
            return 200, {}, {"major": 3, "minor": 1, "patch": 0}
        if url.endswith("/api/server/about"):
            return 200, {}, {"version": "v3.1.0", "licensed": True}
        if url.endswith("/api/server/statistics"):
            return 200, {}, {"photos": 1240, "videos": 45, "usage": 5368709120}
        if url.endswith("/api/people"):
            return 200, {}, {"people": [{"id": "p-1", "name": "Max", "isHidden": False}, {"id": "p-2", "name": "", "isHidden": False}]}
        if url.endswith("/api/search/smart") and method == "POST":
            return 200, {}, {"assets": {"items": [{"id": "a-1", "type": "IMAGE", "originalFileName": "snap.jpg", "fileCreatedAt": "2026-12-13T12:00:00Z", "exifInfo": {"model": "cam_front", "description": "Max at desk"}}]}}
        if url.endswith("/api/libraries"):
            return 200, {}, [{"id": "lib-1", "name": "Frigate AI", "assetCount": 820, "importPaths": ["/frigate/clips/ai_events"], "refreshedAt": "2026-12-13T15:00:00Z"}]
        if url.endswith("/api/libraries/lib-1/scan") and method == "POST":
            return 204, {}, {}
        return 404, {}, {"error": f"Unhandled mock URL: {url}"}

    return _mock


class TestHAImmichMCP(unittest.TestCase):
    def setUp(self):
        self.cfg = BridgeConfig(
            ha_url="http://ha.local:8123",
            ha_token="dummy-ha-token",
            ha_mcp_url="http://ha.local:8123/api/mcp",
            frigate_url="http://frigate.local:5000",
            immich_url="http://immich.local:2283",
            immich_api_key="dummy-immich-key",
            site_name="Studio Lab",
        )
        self.bridge = HAImmichBridge(self.cfg, http_fn=make_mock_http())
        self.dispatcher = MCPServerDispatcher(self.bridge)

    def test_mcp_initialize_and_tools_list(self):
        resp, sid = self.dispatcher.handle_jsonrpc({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        self.assertIsNotNone(sid)
        self.assertEqual(resp["result"]["serverInfo"]["name"], "ha-immich-frigate-mcp")

        resp2, _ = self.dispatcher.handle_jsonrpc({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}, session_id=sid)
        names = {t["name"] for t in resp2["result"]["tools"]}
        self.assertIn("ha_immich_unified_report", names)
        self.assertIn("immich_smart_search", names)
        self.assertIn("frigate_get_studio_digest", names)
        self.assertIn("venice_get_model_routing", names)
        self.assertGreaterEqual(len(names), 22)

    def test_unified_report_and_telegram_card(self):
        report = self.bridge.ha_immich_unified_report()
        self.assertTrue(report["ok"])
        self.assertTrue(report["home_assistant"]["mcp_server_loaded"])
        self.assertEqual(report["immich"]["version"], "3.1.0")
        self.assertEqual(report["immich_statistics"]["photos"], 1240)
        card = report["telegram_card"]
        self.assertIn("Studio Lab", card)
        self.assertIn("2026.12.1", card)
        self.assertIn("v3.1.0", card)
        self.assertNotIn("\\n", card)

    def test_person_activity_report_and_immich_tools(self):
        rep = self.bridge.ha_immich_person_activity_report(person="Max", hours=24)
        self.assertTrue(rep["ok"])
        self.assertEqual(len(rep["frigate_person_events"]), 1)
        self.assertEqual(len(rep["immich_people"]), 1)
        self.assertEqual(rep["immich_people"][0]["name"], "Max")
        self.assertEqual(len(rep["immich_smart_matches"]), 1)

        libs = self.bridge.immich_list_libraries()
        self.assertEqual(libs["libraries"][0]["id"], "lib-1")
        scan = self.bridge.immich_scan_library("lib-1")
        self.assertTrue(scan["ok"])

    def test_destructive_service_guard(self):
        blocked = self.bridge.ha_call_service("homeassistant", "restart")
        self.assertFalse(blocked["ok"])
        self.assertTrue(blocked["confirmation_required"])

        allowed = self.bridge.ha_call_service("light", "turn_off", {"entity_id": "light.hall"})
        self.assertTrue(allowed["ok"])

    def test_immich_missing_api_key_graceful(self):
        cfg_no_key = BridgeConfig(ha_url="http://ha.local:8123", immich_url="http://immich.local:2283", immich_api_key="")
        br = HAImmichBridge(cfg_no_key, http_fn=make_mock_http())
        info = br.immich_server_info()
        self.assertTrue(info["ok"])
        self.assertFalse(info["api_key_configured"])
        stats = br.immich_get_statistics()
        self.assertFalse(stats["ok"])
        self.assertTrue(stats["auth_required"])

    def test_streamable_http_roundtrip(self):
        srv = create_http_server(self.dispatcher, host="127.0.0.1", port=0)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=5) as r:
                health = json.loads(r.read().decode())
                self.assertTrue(health["ok"])

            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/mcp",
                data=json.dumps({"jsonrpc": "2.0", "id": 10, "method": "tools/call", "params": {"name": "ha_mcp_list_upstream_tools", "arguments": {}}}).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=5) as r2:
                body = json.loads(r2.read().decode())
                payload = json.loads(body["result"]["content"][0]["text"])
                self.assertTrue(payload["ok"])
                self.assertEqual(payload["count"], 1)
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
