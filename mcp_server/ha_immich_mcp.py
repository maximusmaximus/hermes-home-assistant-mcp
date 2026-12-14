#!/usr/bin/env python3
"""
Unified Home Assistant + Frigate + Immich + Venice MCP Server.

Exposes a standards-compliant Model Context Protocol (MCP) JSON-RPC 2.0 server over
both Streamable HTTP (`POST /mcp`, `GET /health`) and stdio (`--stdio`), unifying:
  1. Official Home Assistant `/api/mcp` passthrough (all native HA Assist & Admin tools)
  2. Extended Home Assistant Core REST/Supervisor diagnostics & safe service control
  3. Frigate NVR stats, AI-described events, and Studio Activity Digests
  4. Immich server health, statistics, face-recognized people, CLIP smart search,
     EXIF metadata search, albums, external libraries, library scans, and job queues
  5. Cross-system HA <-> Frigate <-> Immich unified status & person-aware reporting
  6. Venice.ai 5-role inference model routing inspection
"""

from __future__ import annotations

import argparse
import dataclasses
import http.server
import json
import logging
import os
import socketserver
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Any, Callable

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
logger = logging.getLogger("ha-immich-mcp")

MCP_PROTOCOL_VERSION = "2025-03-26"
SERVER_NAME = "ha-immich-frigate-mcp"
SERVER_VERSION = "2.0.0"

DESTRUCTIVE_HA_SERVICES = {
    ("homeassistant", "restart"),
    ("homeassistant", "stop"),
    ("hassio", "host_reboot"),
    ("hassio", "host_shutdown"),
    ("hassio", "addon_restart"),
}


@dataclasses.dataclass
class BridgeConfig:
    ha_url: str = ""
    ha_token: str = ""
    ha_mcp_url: str = ""
    frigate_url: str = ""
    immich_url: str = ""
    immich_api_key: str = ""
    model_routing_path: str = "config/model_routing.json"
    timeout_seconds: int = 12
    site_name: str = "Home Assistant Studio"

    @classmethod
    def from_env(cls, env_file: str | None = None) -> "BridgeConfig":
        file_vars: dict[str, str] = {}
        candidates = [env_file] if env_file else [".env", "config/.env"]
        for path in candidates:
            if path and os.path.exists(path):
                with open(path, "r", encoding="utf-8") as f:
                    for raw in f:
                        line = raw.strip()
                        if "=" in line and not line.startswith("#"):
                            k, v = line.split("=", 1)
                            file_vars[k.strip()] = v.strip().strip("\"'")

        def get(key: str, *aliases: str, default: str = "") -> str:
            for k in (key, *aliases):
                val = os.getenv(k) or file_vars.get(k)
                if val:
                    return val.strip()
            return default

        ha_url = get("HA_URL", "HOMEASSISTANT_BASE_URL", default="http://homeassistant.local:8123").rstrip("/")
        if ha_url.endswith("/api/mcp"):
            ha_url = ha_url[: -len("/api/mcp")]
        ha_mcp_url = get("HOMEASSISTANT_URL", "HA_MCP_URL", default=f"{ha_url}/api/mcp").rstrip("/")
        if not ha_mcp_url.endswith("/api/mcp"):
            ha_mcp_url = f"{ha_mcp_url}/api/mcp"

        return cls(
            ha_url=ha_url,
            ha_token=get("HA_TOKEN", "MCP_HOMEASSISTANT_API_KEY", "HA_LONG_LIVED_ACCESS_TOKEN"),
            ha_mcp_url=ha_mcp_url,
            frigate_url=get("FRIGATE_URL", default="").rstrip("/"),
            immich_url=get("IMMICH_URL", default="").rstrip("/"),
            immich_api_key=get("IMMICH_API_KEY"),
            model_routing_path=get("VENICE_MODEL_ROUTING_PATH", default="config/model_routing.json"),
            timeout_seconds=int(get("MCP_HTTP_TIMEOUT", default="12")),
            site_name=get("SITE_NAME", default="Home Assistant Studio"),
        )


def _http_json(
    url: str,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    payload: Any = None,
    timeout: int = 12,
) -> tuple[int, dict[str, str], Any]:
    hdrs = {"Accept": "application/json"}
    if headers:
        hdrs.update(headers)
    body = None
    if payload is not None:
        body = json.dumps(payload).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=body, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
            resp_headers = {k.lower(): v for k, v in resp.headers.items()}
            if not raw.strip():
                return resp.status, resp_headers, {}
            try:
                return resp.status, resp_headers, json.loads(raw)
            except json.JSONDecodeError:
                return resp.status, resp_headers, {"raw": raw}
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", "replace")
        try:
            parsed = json.loads(err_body)
        except Exception:
            parsed = {"error": err_body or str(exc)}
        return exc.code, {}, parsed
    except Exception as exc:
        return 0, {}, {"error": str(exc)}


class HAImmichBridge:
    """Client orchestrator unifying HA Core, HA /api/mcp, Frigate, Immich, and Venice routing."""

    def __init__(self, config: BridgeConfig, http_fn: Callable[..., tuple[int, dict[str, str], Any]] = _http_json):
        self.config = config
        self.http_fn = http_fn

    # --- Home Assistant helpers ---
    def _ha_headers(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        h: dict[str, str] = {}
        if self.config.ha_token:
            h["Authorization"] = f"Bearer {self.config.ha_token}"
        if extra:
            h.update(extra)
        return h

    def ha_rest(self, path: str, method: str = "GET", payload: Any = None) -> dict[str, Any]:
        if not self.config.ha_url:
            return {"ok": False, "error": "HA_URL is not configured"}
        url = f"{self.config.ha_url}{path}"
        status, _, data = self.http_fn(
            url, method=method, headers=self._ha_headers(), payload=payload, timeout=self.config.timeout_seconds
        )
        return {"ok": 200 <= status < 300, "status": status, "data": data}

    def ha_mcp_rpc(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        if not self.config.ha_mcp_url:
            return {"ok": False, "error": "HA_MCP_URL is not configured"}
        headers = self._ha_headers({"Accept": "application/json, text/event-stream"})
        init_payload = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            },
        }
        st, hdrs, init_data = self.http_fn(
            self.config.ha_mcp_url, method="POST", headers=headers, payload=init_payload, timeout=self.config.timeout_seconds
        )
        if st != 200:
            return {"ok": False, "status": st, "stage": "initialize", "error": init_data}
        sid = hdrs.get("mcp-session-id")
        if sid:
            headers["Mcp-Session-Id"] = sid
        self.http_fn(
            self.config.ha_mcp_url,
            method="POST",
            headers=headers,
            payload={"jsonrpc": "2.0", "method": "notifications/initialized"},
            timeout=self.config.timeout_seconds,
        )
        st2, _, res_data = self.http_fn(
            self.config.ha_mcp_url,
            method="POST",
            headers=headers,
            payload={"jsonrpc": "2.0", "id": 2, "method": method, "params": params or {}},
            timeout=self.config.timeout_seconds,
        )
        return {"ok": st2 == 200 and "error" not in res_data, "status": st2, "result": res_data.get("result", res_data)}

    # --- Frigate helpers ---
    def frigate_get(self, path: str) -> dict[str, Any]:
        if not self.config.frigate_url:
            return {"ok": False, "error": "FRIGATE_URL is not configured"}
        url = f"{self.config.frigate_url}{path}"
        status, _, data = self.http_fn(url, method="GET", timeout=self.config.timeout_seconds)
        return {"ok": 200 <= status < 300, "status": status, "data": data}

    # --- Immich helpers ---
    def immich_api(self, path: str, method: str = "GET", payload: Any = None, require_key: bool = True) -> dict[str, Any]:
        if not self.config.immich_url:
            return {"ok": False, "error": "IMMICH_URL is not configured"}
        if require_key and not self.config.immich_api_key:
            return {
                "ok": False,
                "auth_required": True,
                "status": 401,
                "error": "IMMICH_API_KEY is not configured. Generate an API key in Immich User Settings -> API Keys.",
            }
        headers = {"x-api-key": self.config.immich_api_key} if self.config.immich_api_key else {}
        url = f"{self.config.immich_url}{path}"
        status, _, data = self.http_fn(
            url, method=method, headers=headers, payload=payload, timeout=self.config.timeout_seconds
        )
        return {"ok": 200 <= status < 300, "status": status, "data": data}

    # --- Tool Implementations ---
    def ha_mcp_list_upstream_tools(self) -> dict[str, Any]:
        res = self.ha_mcp_rpc("tools/list", {})
        if not res.get("ok"):
            return res
        tools = res.get("result", {}).get("tools", [])
        return {
            "ok": True,
            "count": len(tools),
            "tools": [{"name": t.get("name"), "description": (t.get("description") or "")[:160]} for t in tools],
        }

    def ha_mcp_call_upstream_tool(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        return self.ha_mcp_rpc("tools/call", {"name": name, "arguments": arguments or {}})

    def ha_get_overview(self) -> dict[str, Any]:
        cfg_res = self.ha_rest("/api/config")
        st_res = self.ha_rest("/api/states")
        if not cfg_res.get("ok"):
            return {"ok": False, "error": cfg_res.get("data"), "status": cfg_res.get("status")}
        cfg = cfg_res["data"] if isinstance(cfg_res["data"], dict) else {}
        states = st_res["data"] if (st_res.get("ok") and isinstance(st_res["data"], list)) else []
        domain_counts: dict[str, int] = {}
        lights_on: list[str] = []
        unavailable: list[str] = []
        pending_updates: list[str] = []
        for s in states:
            eid = str(s.get("entity_id", ""))
            state = str(s.get("state", ""))
            attrs = s.get("attributes") or {}
            fname = attrs.get("friendly_name", eid)
            dom = eid.split(".", 1)[0] if "." in eid else "unknown"
            domain_counts[dom] = domain_counts.get(dom, 0) + 1
            if dom == "light" and state == "on":
                lights_on.append(fname)
            if state == "unavailable":
                unavailable.append(eid)
            if dom == "update" and state == "on":
                pending_updates.append(fname)
        return {
            "ok": True,
            "location_name": cfg.get("location_name", self.config.site_name),
            "version": cfg.get("version", "unknown"),
            "state": cfg.get("state", "UNKNOWN"),
            "time_zone": cfg.get("time_zone", ""),
            "mcp_server_loaded": "mcp_server" in (cfg.get("components") or []),
            "total_entities": len(states),
            "domain_counts": domain_counts,
            "lights_on_count": len(lights_on),
            "lights_on": lights_on[:25],
            "unavailable_count": len(unavailable),
            "unavailable_sample": unavailable[:15],
            "pending_updates_count": len(pending_updates),
            "pending_updates": pending_updates[:15],
        }

    def ha_list_entities(
        self, domain: str = "", query: str = "", state_filter: str = "", limit: int = 50
    ) -> dict[str, Any]:
        st_res = self.ha_rest("/api/states")
        if not st_res.get("ok") or not isinstance(st_res["data"], list):
            return {"ok": False, "error": st_res.get("data"), "status": st_res.get("status")}
        q = query.strip().lower()
        dom_f = domain.strip().lower()
        st_f = state_filter.strip().lower()
        matched = []
        for s in st_res["data"]:
            eid = str(s.get("entity_id", ""))
            st_val = str(s.get("state", ""))
            attrs = s.get("attributes") or {}
            fname = str(attrs.get("friendly_name", ""))
            if dom_f and not eid.lower().startswith(f"{dom_f}."):
                continue
            if st_f and st_val.lower() != st_f:
                continue
            if q and q not in eid.lower() and q not in fname.lower():
                continue
            matched.append(
                {
                    "entity_id": eid,
                    "name": fname or eid,
                    "state": st_val,
                    "unit": attrs.get("unit_of_measurement"),
                    "last_changed": s.get("last_changed"),
                }
            )
        return {"ok": True, "total_matched": len(matched), "entities": matched[: max(1, min(limit, 200))]}

    def ha_call_service(
        self,
        domain: str,
        service: str,
        service_data: dict[str, Any] | None = None,
        confirm_destructive: bool = False,
    ) -> dict[str, Any]:
        key = (domain.strip().lower(), service.strip().lower())
        if key in DESTRUCTIVE_HA_SERVICES and not confirm_destructive:
            return {
                "ok": False,
                "confirmation_required": True,
                "error": f"Service {domain}.{service} is destructive. Re-invoke with confirm_destructive=true after explicit user confirmation.",
            }
        return self.ha_rest(f"/api/services/{domain}/{service}", method="POST", payload=service_data or {})

    def ha_get_history(self, entity_id: str, hours: int = 12) -> dict[str, Any]:
        hours = max(1, min(int(hours), 168))
        ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - hours * 3600))
        q = urllib.parse.urlencode({"filter_entity_id": entity_id, "minimal_response": "1"})
        res = self.ha_rest(f"/api/history/period/{ts}?{q}")
        if not res.get("ok"):
            return res
        series = res["data"][0] if (isinstance(res["data"], list) and res["data"]) else []
        compact = [{"state": x.get("state"), "last_changed": x.get("last_changed")} for x in series[-40:]]
        return {"ok": True, "entity_id": entity_id, "hours": hours, "points": len(series), "recent_changes": compact}

    def ha_get_system_logs(self, lines: int = 40) -> dict[str, Any]:
        res = self.ha_rest("/api/error_log")
        if not res.get("ok"):
            return res
        raw = res["data"].get("raw", "") if isinstance(res["data"], dict) else str(res["data"])
        log_lines = [ln for ln in raw.splitlines() if ln.strip()]
        error_lines = [ln for ln in log_lines if " ERROR " in ln or " WARNING " in ln]
        return {
            "ok": True,
            "total_lines": len(log_lines),
            "error_or_warning_count": len(error_lines),
            "tail": log_lines[-max(1, min(lines, 150)) :],
        }

    def ha_list_updates(self) -> dict[str, Any]:
        res = self.ha_list_entities(domain="update", limit=100)
        if not res.get("ok"):
            return res
        pending = [e for e in res["entities"] if e["state"] == "on"]
        return {"ok": True, "pending_count": len(pending), "pending": pending, "total_update_entities": res["total_matched"]}

    def frigate_get_stats(self) -> dict[str, Any]:
        ver = self.frigate_get("/api/version")
        st = self.frigate_get("/api/stats")
        if not st.get("ok"):
            return {"ok": False, "error": st.get("data") or st.get("error")}
        d = st["data"] if isinstance(st["data"], dict) else {}
        cams = {}
        for cname, cinfo in (d.get("cameras") or {}).items():
            cams[cname] = {
                "camera_fps": cinfo.get("camera_fps"),
                "detection_fps": cinfo.get("detection_fps"),
                "process_fps": cinfo.get("process_fps"),
            }
        detectors = {k: {"inference_speed_ms": v.get("inference_speed")} for k, v in (d.get("detectors") or {}).items()}
        version_str = ver["data"].get("raw", ver["data"]) if isinstance(ver.get("data"), dict) else ver.get("data")
        return {
            "ok": True,
            "version": str(version_str).strip() if ver.get("ok") else "unknown",
            "uptime_seconds": (d.get("service") or {}).get("uptime"),
            "cameras": cams,
            "detectors": detectors,
        }

    def frigate_list_events(
        self, camera: str = "", label: str = "", sub_label: str = "", hours: int = 24, limit: int = 20
    ) -> dict[str, Any]:
        after_ts = int(time.time() - max(1, min(hours, 168)) * 3600)
        params: dict[str, Any] = {"after": after_ts, "limit": max(1, min(limit, 100))}
        if camera:
            params["cameras"] = camera
        if label:
            params["labels"] = label
        if sub_label:
            params["sub_labels"] = sub_label
        res = self.frigate_get(f"/api/events?{urllib.parse.urlencode(params)}")
        if not res.get("ok") or not isinstance(res["data"], list):
            return {"ok": False, "error": res.get("data") or res.get("error")}
        events = []
        for ev in res["data"]:
            ev_data = ev.get("data") or {}
            events.append(
                {
                    "id": ev.get("id"),
                    "camera": ev.get("camera"),
                    "label": ev.get("label"),
                    "sub_label": ev.get("sub_label"),
                    "start_time": ev.get("start_time"),
                    "zones": ev.get("zones") or [],
                    "has_snapshot": ev.get("has_snapshot"),
                    "description": (ev_data.get("description") or "")[:240],
                }
            )
        return {"ok": True, "count": len(events), "events": events}

    def frigate_get_studio_digest(self) -> dict[str, Any]:
        # Primary source: HA /local/ai_vision/latest_digest.json produced by studio_digest.py
        if self.config.ha_url:
            st, _, data = self.http_fn(
                f"{self.config.ha_url}/local/ai_vision/latest_digest.json", timeout=self.config.timeout_seconds
            )
            if st == 200 and isinstance(data, dict) and "total_24h" in data:
                return {"ok": True, "source": "ha_studio_digest", "digest": data}
        # Fallback: compute lightweight 24h digest directly from Frigate events
        evs = self.frigate_list_events(hours=24, limit=100)
        if not evs.get("ok"):
            return {"ok": False, "error": "Neither HA latest_digest.json nor Frigate API available"}
        by_cam: dict[str, int] = {}
        by_person: dict[str, int] = {}
        for e in evs["events"]:
            c = e.get("camera") or "unknown"
            by_cam[c] = by_cam.get(c, 0) + 1
            sub = e.get("sub_label")
            who = sub[0] if isinstance(sub, list) and sub else (str(sub) if sub else "Unknown")
            if e.get("label") == "person":
                by_person[who] = by_person.get(who, 0) + 1
        return {
            "ok": True,
            "source": "frigate_live_fallback",
            "digest": {
                "total_24h": evs["count"],
                "by_camera_24h": by_cam,
                "by_person_24h": by_person,
            },
        }

    def immich_server_info(self) -> dict[str, Any]:
        ping = self.immich_api("/api/server/ping", require_key=False)
        ver = self.immich_api("/api/server/version", require_key=False)
        about = self.immich_api("/api/server/about", require_key=True) if self.config.immich_api_key else {"ok": False, "auth_required": True}
        vdata = ver.get("data") if isinstance(ver.get("data"), dict) else {}
        version = (
            f"{vdata.get('major')}.{vdata.get('minor')}.{vdata.get('patch')}"
            if "major" in vdata
            else "unknown"
        )
        return {
            "ok": bool(ping.get("ok")),
            "online": bool(ping.get("ok")),
            "url": self.config.immich_url,
            "version": version,
            "api_key_configured": bool(self.config.immich_api_key),
            "about": about.get("data") if about.get("ok") else None,
        }

    def immich_get_statistics(self) -> dict[str, Any]:
        return self.immich_api("/api/server/statistics", require_key=True)

    def immich_list_people(self, named_only: bool = True, limit: int = 50) -> dict[str, Any]:
        res = self.immich_api("/api/people", require_key=True)
        if not res.get("ok"):
            return res
        raw_people = res["data"].get("people", []) if isinstance(res["data"], dict) else []
        out = []
        for p in raw_people:
            name = (p.get("name") or "").strip()
            if named_only and not name:
                continue
            out.append({"id": p.get("id"), "name": name or "(unnamed)", "is_hidden": bool(p.get("isHidden"))})
        return {"ok": True, "total": len(raw_people), "returned": len(out[:limit]), "people": out[:limit]}

    def immich_smart_search(self, query: str, size: int = 12, person_ids: list[str] | None = None) -> dict[str, Any]:
        body: dict[str, Any] = {"query": query, "size": max(1, min(size, 50))}
        if person_ids:
            body["personIds"] = person_ids
        res = self.immich_api("/api/search/smart", method="POST", payload=body, require_key=True)
        if not res.get("ok"):
            return res
        items = ((res["data"].get("assets") or {}).get("items") or []) if isinstance(res["data"], dict) else []
        compact = [
            {
                "id": a.get("id"),
                "type": a.get("type"),
                "file_name": a.get("originalFileName"),
                "created_at": a.get("fileCreatedAt"),
                "camera_model": (a.get("exifInfo") or {}).get("model"),
                "description": ((a.get("exifInfo") or {}).get("description") or "")[:200],
            }
            for a in items
        ]
        return {"ok": True, "query": query, "count": len(compact), "assets": compact}

    def immich_search_metadata(
        self, make: str = "", model: str = "", query_text: str = "", size: int = 15
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"size": max(1, min(size, 50))}
        if make:
            body["make"] = make
        if model:
            body["model"] = model
        if query_text:
            body["description"] = query_text
        res = self.immich_api("/api/search/metadata", method="POST", payload=body, require_key=True)
        if not res.get("ok"):
            return res
        items = ((res["data"].get("assets") or {}).get("items") or []) if isinstance(res["data"], dict) else []
        compact = [
            {
                "id": a.get("id"),
                "file_name": a.get("originalFileName"),
                "created_at": a.get("fileCreatedAt"),
                "make": (a.get("exifInfo") or {}).get("make"),
                "model": (a.get("exifInfo") or {}).get("model"),
                "description": ((a.get("exifInfo") or {}).get("description") or "")[:200],
            }
            for a in items
        ]
        return {"ok": True, "count": len(compact), "assets": compact}

    def immich_list_albums(self) -> dict[str, Any]:
        res = self.immich_api("/api/albums", require_key=True)
        if not res.get("ok"):
            return res
        albums = res["data"] if isinstance(res["data"], list) else []
        return {
            "ok": True,
            "count": len(albums),
            "albums": [
                {"id": a.get("id"), "name": a.get("albumName"), "asset_count": a.get("assetCount", 0)}
                for a in albums[:50]
            ],
        }

    def immich_list_libraries(self) -> dict[str, Any]:
        res = self.immich_api("/api/libraries", require_key=True)
        if not res.get("ok"):
            return res
        libs = res["data"] if isinstance(res["data"], list) else []
        return {
            "ok": True,
            "count": len(libs),
            "libraries": [
                {
                    "id": lib.get("id"),
                    "name": lib.get("name"),
                    "asset_count": lib.get("assetCount"),
                    "import_paths": lib.get("importPaths"),
                    "refreshed_at": lib.get("refreshedAt"),
                }
                for lib in libs
            ],
        }

    def immich_scan_library(self, library_id: str) -> dict[str, Any]:
        return self.immich_api(f"/api/libraries/{library_id}/scan", method="POST", payload={}, require_key=True)

    def immich_get_jobs(self) -> dict[str, Any]:
        return self.immich_api("/api/jobs", require_key=True)

    def venice_get_model_routing(self, role: str = "") -> dict[str, Any]:
        path = self.config.model_routing_path
        if path and os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                doc = json.load(f)
        else:
            doc = {
                "provider": "venice.ai",
                "source": "builtin_default",
                "roles": {
                    "main_agent": {"primary": "deepseek-v4-1-flash-1017-uncensored"},
                    "fast_ops": {"primary": "z-ai-glm-5-3-flash"},
                    "vision_camera": {"primary": "qwen-3-8-27b"},
                    "deep_sre": {"primary": "deepseek-v4-pro-0813"},
                    "e2ee_private": {"primary": "e2ee-glm-5-3-flash"},
                },
            }
        if role:
            entry = (doc.get("roles") or {}).get(role)
            return {"ok": bool(entry), "role": role, "config": entry, "updated_at": doc.get("updated_at")}
        return {"ok": True, "routing": doc}

    def ha_immich_unified_report(self) -> dict[str, Any]:
        """Cross-reporting bridge combining HA + Frigate + Immich + AI Vision Digest + Venice Routing."""
        ha = self.ha_get_overview()
        frigate = self.frigate_get_stats() if self.config.frigate_url else {"ok": False, "error": "not configured"}
        immich = self.immich_server_info() if self.config.immich_url else {"ok": False, "error": "not configured"}
        immich_stats = self.immich_get_statistics() if (self.config.immich_url and self.config.immich_api_key) else None
        digest = self.frigate_get_studio_digest()
        venice = self.venice_get_model_routing()

        ha_icon = "🟢" if ha.get("ok") else "🔴"
        fr_icon = "🟢" if frigate.get("ok") else "🟠"
        im_icon = "🟢" if immich.get("ok") else "🟠"

        lines = [
            f"🏥 *{self.config.site_name} — Unified HA + Frigate + Immich Status*",
            "",
            f"{ha_icon} *Home Assistant:* `{ha.get('version', 'offline')}` ({ha.get('state', 'OFFLINE')})",
        ]
        if ha.get("ok"):
            lines.append(
                f"• *Entities:* `{ha['total_entities']}` | *Lights On:* `{ha['lights_on_count']}` | *Updates:* `{ha['pending_updates_count']}` | *MCP:* `{'active' if ha.get('mcp_server_loaded') else 'inactive'}`"
            )
        if frigate.get("ok"):
            cam_names = ", ".join(frigate.get("cameras", {}).keys()) or "none"
            lines.append(f"{fr_icon} *Frigate NVR:* `{frigate.get('version')}` | *Cameras:* `{cam_names}`")
        else:
            lines.append(f"{fr_icon} *Frigate NVR:* `unavailable`")

        if immich.get("ok"):
            im_line = f"{im_icon} *Immich:* `v{immich.get('version')}`"
            if immich_stats and immich_stats.get("ok") and isinstance(immich_stats.get("data"), dict):
                sd = immich_stats["data"]
                im_line += f" | *Photos:* `{sd.get('photos', 0)}` | *Videos:* `{sd.get('videos', 0)}`"
            elif not immich.get("api_key_configured"):
                im_line += " | *API Key:* `pending (ping/version OK)`"
            lines.append(im_line)
        else:
            lines.append(f"{im_icon} *Immich:* `unavailable`")

        if digest.get("ok"):
            dg = digest.get("digest", {})
            lines.append("")
            lines.append("📊 *AI Vision & People Digest (24h / 7d):*")
            lines.append(
                f"• *Events:* `{dg.get('total_24h', 0)}` (24h) / `{dg.get('total_7d', 'n/a')}` (7d)"
            )
            if "max_24h" in dg or "sarah_24h" in dg:
                lines.append(
                    f"• *People (24h):* Max `{dg.get('max_24h', 0)}` | Sarah `{dg.get('sarah_24h', 0)}` | Unknown `{dg.get('unknown_24h', 0)}`"
                )

        roles = (venice.get("routing") or {}).get("roles") or {}
        if roles:
            lines.append("")
            lines.append("🤖 *Venice.ai Inference Routing:*")
            lines.append(
                f"• *Main:* `{(roles.get('main_agent') or {}).get('primary', 'n/a')}` | *Vision:* `{(roles.get('vision_camera') or {}).get('primary', 'n/a')}`"
            )

        return {
            "ok": True,
            "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "home_assistant": ha,
            "frigate": frigate,
            "immich": immich,
            "immich_statistics": immich_stats.get("data") if (immich_stats and immich_stats.get("ok")) else None,
            "studio_digest": digest.get("digest") if digest.get("ok") else None,
            "venice_routing": roles,
            "telegram_card": "\n".join(lines),
        }

    def ha_immich_person_activity_report(self, person: str = "", hours: int = 24) -> dict[str, Any]:
        """Correlate Frigate AI detections, Studio Digest attendance, and Immich people/assets."""
        digest = self.frigate_get_studio_digest()
        fr_events = self.frigate_list_events(label="person", sub_label=person, hours=hours, limit=25)
        immich_people = self.immich_list_people(named_only=True) if self.config.immich_api_key else {"ok": False, "auth_required": True}
        immich_matches = None
        if person and self.config.immich_api_key:
            immich_matches = self.immich_smart_search(query=person, size=10)
        return {
            "ok": True,
            "person_filter": person or "all",
            "hours": hours,
            "studio_digest": digest.get("digest") if digest.get("ok") else None,
            "frigate_person_events": fr_events.get("events", []) if fr_events.get("ok") else [],
            "immich_people": immich_people.get("people", []) if immich_people.get("ok") else [],
            "immich_auth_required": bool(immich_people.get("auth_required")),
            "immich_smart_matches": immich_matches.get("assets", []) if (immich_matches and immich_matches.get("ok")) else [],
        }


class MCPServerDispatcher:
    """Pure-Python JSON-RPC 2.0 Model Context Protocol dispatcher (Streamable HTTP + stdio)."""

    def __init__(self, bridge: HAImmichBridge):
        self.bridge = bridge
        self.sessions: set[str] = set()
        self._tools: dict[str, dict[str, Any]] = self._register_tools()

    def _register_tools(self) -> dict[str, dict[str, Any]]:
        b = self.bridge
        return {
            "ha_mcp_list_upstream_tools": {
                "description": "Discover all native Home Assistant /api/mcp tools exposed by HA Core.",
                "inputSchema": {"type": "object", "properties": {}},
                "handler": lambda args: b.ha_mcp_list_upstream_tools(),
            },
            "ha_mcp_call_upstream_tool": {
                "description": "Invoke any official Home Assistant /api/mcp tool by name and arguments.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "name": {"type": "string", "description": "Upstream HA MCP tool name"},
                        "arguments": {"type": "object", "description": "Tool arguments"},
                    },
                    "required": ["name"],
                },
                "handler": lambda args: b.ha_mcp_call_upstream_tool(args["name"], args.get("arguments") or {}),
            },
            "ha_get_overview": {
                "description": "Get Home Assistant Core status, version, MCP state, active lights, unavailable entities, and pending updates.",
                "inputSchema": {"type": "object", "properties": {}},
                "handler": lambda args: b.ha_get_overview(),
            },
            "ha_list_entities": {
                "description": "List and filter Home Assistant entities by domain, substring query, or state.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "domain": {"type": "string"},
                        "query": {"type": "string"},
                        "state_filter": {"type": "string"},
                        "limit": {"type": "integer", "default": 50},
                    },
                },
                "handler": lambda args: b.ha_list_entities(
                    domain=args.get("domain", ""),
                    query=args.get("query", ""),
                    state_filter=args.get("state_filter", ""),
                    limit=int(args.get("limit", 50)),
                ),
            },
            "ha_call_service": {
                "description": "Call a Home Assistant service (destructive actions require confirm_destructive=true).",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "domain": {"type": "string"},
                        "service": {"type": "string"},
                        "service_data": {"type": "object"},
                        "confirm_destructive": {"type": "boolean", "default": False},
                    },
                    "required": ["domain", "service"],
                },
                "handler": lambda args: b.ha_call_service(
                    domain=args["domain"],
                    service=args["service"],
                    service_data=args.get("service_data") or {},
                    confirm_destructive=bool(args.get("confirm_destructive", False)),
                ),
            },
            "ha_get_history": {
                "description": "Fetch Home Assistant entity state history over the last N hours.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "entity_id": {"type": "string"},
                        "hours": {"type": "integer", "default": 12},
                    },
                    "required": ["entity_id"],
                },
                "handler": lambda args: b.ha_get_history(args["entity_id"], int(args.get("hours", 12))),
            },
            "ha_get_system_logs": {
                "description": "Retrieve recent Home Assistant Core error log lines and warning/error counts.",
                "inputSchema": {
                    "type": "object",
                    "properties": {"lines": {"type": "integer", "default": 40}},
                },
                "handler": lambda args: b.ha_get_system_logs(int(args.get("lines", 40))),
            },
            "ha_list_updates": {
                "description": "List all pending Home Assistant Core, OS, Supervisor, Add-on, and integration updates.",
                "inputSchema": {"type": "object", "properties": {}},
                "handler": lambda args: b.ha_list_updates(),
            },
            "frigate_get_stats": {
                "description": "Retrieve Frigate NVR version, camera FPS, uptime, and detector inference stats.",
                "inputSchema": {"type": "object", "properties": {}},
                "handler": lambda args: b.frigate_get_stats(),
            },
            "frigate_list_events": {
                "description": "List recent Frigate detection events with AI descriptions and person sub-labels.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "camera": {"type": "string"},
                        "label": {"type": "string"},
                        "sub_label": {"type": "string"},
                        "hours": {"type": "integer", "default": 24},
                        "limit": {"type": "integer", "default": 20},
                    },
                },
                "handler": lambda args: b.frigate_list_events(
                    camera=args.get("camera", ""),
                    label=args.get("label", ""),
                    sub_label=args.get("sub_label", ""),
                    hours=int(args.get("hours", 24)),
                    limit=int(args.get("limit", 20)),
                ),
            },
            "frigate_get_studio_digest": {
                "description": "Get the automated AI Vision 24h & 7d Studio Activity Digest with per-person attendance and zones.",
                "inputSchema": {"type": "object", "properties": {}},
                "handler": lambda args: b.frigate_get_studio_digest(),
            },
            "immich_server_info": {
                "description": "Check Immich server reachability, version, and API key readiness.",
                "inputSchema": {"type": "object", "properties": {}},
                "handler": lambda args: b.immich_server_info(),
            },
            "immich_get_statistics": {
                "description": "Get Immich media library totals (photos, videos, disk usage).",
                "inputSchema": {"type": "object", "properties": {}},
                "handler": lambda args: b.immich_get_statistics(),
            },
            "immich_list_people": {
                "description": "List face-recognized people in Immich.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "named_only": {"type": "boolean", "default": True},
                        "limit": {"type": "integer", "default": 50},
                    },
                },
                "handler": lambda args: b.immich_list_people(
                    named_only=bool(args.get("named_only", True)), limit=int(args.get("limit", 50))
                ),
            },
            "immich_smart_search": {
                "description": "Run CLIP natural-language smart search across Immich media and indexed camera snapshots.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "query": {"type": "string"},
                        "size": {"type": "integer", "default": 12},
                        "person_ids": {"type": "array", "items": {"type": "string"}},
                    },
                    "required": ["query"],
                },
                "handler": lambda args: b.immich_smart_search(
                    query=args["query"], size=int(args.get("size", 12)), person_ids=args.get("person_ids")
                ),
            },
            "immich_search_metadata": {
                "description": "Search Immich assets by EXIF metadata (e.g. make='Frigate AI Vision', camera model, description).",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "make": {"type": "string"},
                        "model": {"type": "string"},
                        "query_text": {"type": "string"},
                        "size": {"type": "integer", "default": 15},
                    },
                },
                "handler": lambda args: b.immich_search_metadata(
                    make=args.get("make", ""),
                    model=args.get("model", ""),
                    query_text=args.get("query_text", ""),
                    size=int(args.get("size", 15)),
                ),
            },
            "immich_list_albums": {
                "description": "List Immich photo/video albums and asset counts.",
                "inputSchema": {"type": "object", "properties": {}},
                "handler": lambda args: b.immich_list_albums(),
            },
            "immich_list_libraries": {
                "description": "List Immich external and upload libraries (including Frigate snapshot libraries).",
                "inputSchema": {"type": "object", "properties": {}},
                "handler": lambda args: b.immich_list_libraries(),
            },
            "immich_scan_library": {
                "description": "Trigger an Immich external library rescan by library ID.",
                "inputSchema": {
                    "type": "object",
                    "properties": {"library_id": {"type": "string"}},
                    "required": ["library_id"],
                },
                "handler": lambda args: b.immich_scan_library(args["library_id"]),
            },
            "immich_get_jobs": {
                "description": "Inspect Immich ML/indexing job queues (face recognition, smart search, thumbnails).",
                "inputSchema": {"type": "object", "properties": {}},
                "handler": lambda args: b.immich_get_jobs(),
            },
            "ha_immich_unified_report": {
                "description": "Generate a unified Home Assistant + Frigate + Immich + AI Vision + Venice status report and Telegram card.",
                "inputSchema": {"type": "object", "properties": {}},
                "handler": lambda args: b.ha_immich_unified_report(),
            },
            "ha_immich_person_activity_report": {
                "description": "Correlate Frigate AI detections, Studio Digest attendance, and Immich people/assets.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "person": {"type": "string"},
                        "hours": {"type": "integer", "default": 24},
                    },
                },
                "handler": lambda args: b.ha_immich_person_activity_report(
                    person=args.get("person", ""), hours=int(args.get("hours", 24))
                ),
            },
            "venice_get_model_routing": {
                "description": "Get the active 5-role Venice.ai inference model routing configuration.",
                "inputSchema": {
                    "type": "object",
                    "properties": {"role": {"type": "string"}},
                },
                "handler": lambda args: b.venice_get_model_routing(role=args.get("role", "")),
            },
        }

    def list_tools_schema(self) -> list[dict[str, Any]]:
        return [
            {"name": name, "description": meta["description"], "inputSchema": meta["inputSchema"]}
            for name, meta in self._tools.items()
        ]

    def handle_jsonrpc(self, msg: dict[str, Any], session_id: str | None = None) -> tuple[dict[str, Any] | None, str | None]:
        req_id = msg.get("id")
        method = msg.get("method", "")
        params = msg.get("params") or {}

        if method == "initialize":
            sid = session_id or uuid.uuid4().hex
            self.sessions.add(sid)
            return (
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "protocolVersion": MCP_PROTOCOL_VERSION,
                        "capabilities": {"tools": {"listChanged": False}},
                        "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
                    },
                },
                sid,
            )

        if method == "notifications/initialized":
            return None, session_id

        if method == "ping":
            return {"jsonrpc": "2.0", "id": req_id, "result": {}}, session_id

        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": self.list_tools_schema()}}, session_id

        if method == "tools/call":
            tname = params.get("name", "")
            targs = params.get("arguments") or {}
            tool = self._tools.get(tname)
            if not tool:
                return (
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "error": {"code": -32601, "message": f"Unknown tool: {tname}"},
                    },
                    session_id,
                )
            try:
                result_obj = tool["handler"](targs)
                return (
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {
                            "content": [{"type": "text", "text": json.dumps(result_obj, indent=2)}],
                            "isError": not bool(result_obj.get("ok", True)),
                        },
                    },
                    session_id,
                )
            except Exception as exc:
                return (
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {
                            "content": [{"type": "text", "text": json.dumps({"ok": False, "error": str(exc)})}],
                            "isError": True,
                        },
                    },
                    session_id,
                )

        return (
            {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Method not found: {method}"}},
            session_id,
        )


def create_http_server(dispatcher: MCPServerDispatcher, host: str = "127.0.0.1", port: int = 8790, bearer_token: str = ""):
    class ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
        daemon_threads = True
        allow_reuse_address = True

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            logger.info("%s - %s", self.address_string(), fmt % args)

        def _send_json(self, code: int, payload: Any, extra_headers: dict[str, str] | None = None) -> None:
            raw = json.dumps(payload).encode("utf-8") if payload is not None else b""
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            if extra_headers:
                for k, v in extra_headers.items():
                    self.send_header(k, v)
            self.end_headers()
            if raw:
                self.wfile.write(raw)

        def _authorized(self) -> bool:
            if not bearer_token:
                return True
            auth = self.headers.get("Authorization", "")
            return auth == f"Bearer {bearer_token}"

        def do_GET(self) -> None:
            if self.path in ("/health", "/"):
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "server": SERVER_NAME,
                        "version": SERVER_VERSION,
                        "tools_count": len(dispatcher.list_tools_schema()),
                    },
                )
                return
            self._send_json(405, {"error": "Method not allowed; use POST /mcp"})

        def do_POST(self) -> None:
            if not self._authorized():
                self._send_json(401, {"error": "Unauthorized"})
                return
            if self.path not in ("/mcp", "/api/mcp"):
                self._send_json(404, {"error": "Not found"})
                return
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b"{}"
            try:
                msg = json.loads(raw.decode("utf-8"))
            except json.JSONDecodeError:
                self._send_json(400, {"jsonrpc": "2.0", "error": {"code": -32700, "message": "Parse error"}})
                return
            sid = self.headers.get("Mcp-Session-Id")
            resp, new_sid = dispatcher.handle_jsonrpc(msg, session_id=sid)
            hdrs = {"Mcp-Session-Id": new_sid} if new_sid else {}
            if resp is None:
                self._send_json(202, None, extra_headers=hdrs)
            else:
                self._send_json(200, resp, extra_headers=hdrs)

    return ThreadingHTTPServer((host, port), Handler)


def run_stdio_loop(dispatcher: MCPServerDispatcher) -> None:
    sid = uuid.uuid4().hex
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            err = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
            sys.stdout.write(json.dumps(err) + "\n")
            sys.stdout.flush()
            continue
        resp, sid = dispatcher.handle_jsonrpc(msg, session_id=sid)
        if resp is not None:
            sys.stdout.write(json.dumps(resp) + "\n")
            sys.stdout.flush()


def main() -> int:
    parser = argparse.ArgumentParser(description="Unified Home Assistant + Frigate + Immich + Venice MCP Server")
    parser.add_argument("--env-file", default=None, help="Optional .env file path")
    parser.add_argument("--host", default=os.getenv("MCP_HOST", "127.0.0.1"), help="Bind host for HTTP mode")
    parser.add_argument("--port", type=int, default=int(os.getenv("MCP_PORT", "8790")), help="Bind port for HTTP mode")
    parser.add_argument("--stdio", action="store_true", help="Run JSON-RPC 2.0 over stdin/stdout instead of HTTP")
    args = parser.parse_args()

    cfg = BridgeConfig.from_env(env_file=args.env_file)
    dispatcher = MCPServerDispatcher(HAImmichBridge(cfg))

    if args.stdio:
        run_stdio_loop(dispatcher)
        return 0

    bearer = os.getenv("MCP_SERVER_BEARER_TOKEN", "")
    srv = create_http_server(dispatcher, host=args.host, port=args.port, bearer_token=bearer)
    logger.info("Listening on http://%s:%d/mcp (%d tools)", args.host, args.port, len(dispatcher.list_tools_schema()))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
