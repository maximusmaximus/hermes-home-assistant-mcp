#!/usr/bin/env python3
"""
Standalone Home Assistant + Bridge + Frigate + Immich MCP Diagnostic Probe.
Tests MCP 2025-03-26 Streamable HTTP initialization, session handling, tool discovery,
live context retrieval, and optional Frigate / Immich connectivity.
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request


def rpc(url: str, token: str, payload: dict, session_id: str | None = None):
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if session_id:
        headers["Mcp-Session-Id"] = session_id

    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=12) as resp:
            raw = resp.read().decode("utf-8", "replace")
            sid = resp.headers.get("Mcp-Session-Id") or session_id
            data = json.loads(raw) if raw.strip() else {}
            return resp.status, sid, data
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            data = json.loads(raw)
        except Exception:
            data = {"error": raw}
        return e.code, session_id, data
    except Exception as e:
        return 0, session_id, {"error": str(e)}


def http_get_json(url: str, headers: dict | None = None):
    req = urllib.request.Request(url, headers=headers or {}, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            raw = resp.read().decode("utf-8", "replace")
            try:
                return resp.status, json.loads(raw)
            except Exception:
                return resp.status, {"raw": raw}
    except urllib.error.HTTPError as e:
        return e.code, {"error": e.read().decode("utf-8", "replace")}
    except Exception as e:
        return 0, {"error": str(e)}


def probe_mcp_endpoint(url: str, token: str, sample_tool: str = "homeassistant__GetLiveContext") -> bool:
    print(f"Connecting to MCP endpoint: {url}...")
    status, sid, res = rpc(
        url,
        token,
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "ha-immich-mcp-probe", "version": "2.0.0"},
            },
        },
    )
    if status != 200:
        print(f"[FAIL] Initialize returned status {status}: {res}")
        return False
    server_info = res.get("result", {}).get("serverInfo", {})
    print(f"[OK] Initialized with server: {server_info.get('name')} v{server_info.get('version')}")

    rpc(url, token, {"jsonrpc": "2.0", "method": "notifications/initialized"}, session_id=sid)

    status, sid, res = rpc(url, token, {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}, session_id=sid)
    tools = res.get("result", {}).get("tools", [])
    print(f"[OK] Discovered {len(tools)} tools:")
    for t in tools[:30]:
        print(f"  - {t['name']}: {t.get('description', '')[:70]}")
    if len(tools) > 30:
        print(f"  ... (+{len(tools) - 30} more)")

    tool_names = {t.get("name") for t in tools}
    if sample_tool and sample_tool in tool_names:
        status, _, res = rpc(
            url,
            token,
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": sample_tool, "arguments": {}}},
            session_id=sid,
        )
        if status == 200 and "result" in res:
            print(f"[OK] Sample tool '{sample_tool}' succeeded!")
        else:
            print(f"[WARN] Sample tool '{sample_tool}' returned: {res}")
    return True


def main():
    parser = argparse.ArgumentParser(description="Test Home Assistant, Bridge MCP, Frigate, and Immich endpoints")
    parser.add_argument("--url", required=True, help="MCP endpoint, e.g. http://192.168.1.100:8123/api/mcp")
    parser.add_argument("--token", default="", help="Bearer token (HA LLAT or Bridge token)")
    parser.add_argument("--sample-tool", default="homeassistant__GetLiveContext", help="Optional tool to smoke test")
    parser.add_argument("--frigate-url", default="", help="Optional Frigate URL, e.g. http://192.168.1.100:5000")
    parser.add_argument("--immich-url", default="", help="Optional Immich URL, e.g. http://192.168.1.50:2283")
    parser.add_argument("--immich-api-key", default="", help="Optional Immich API key")
    args = parser.parse_args()

    ok = probe_mcp_endpoint(args.url, args.token, sample_tool=args.sample_tool)

    if args.frigate_url:
        st, data = http_get_json(f"{args.frigate_url.rstrip('/')}/api/version")
        print(f"[{'OK' if st == 200 else 'FAIL'}] Frigate /api/version ({st}): {data}")
        ok = ok and (st == 200)

    if args.immich_url:
        base = args.immich_url.rstrip("/")
        st, ping = http_get_json(f"{base}/api/server/ping")
        _, ver = http_get_json(f"{base}/api/server/version")
        print(f"[{'OK' if st == 200 else 'FAIL'}] Immich ping ({st}): {ping} | version: {ver}")
        ok = ok and (st == 200)
        if args.immich_api_key:
            st2, stats = http_get_json(f"{base}/api/server/statistics", headers={"x-api-key": args.immich_api_key})
            print(f"[{'OK' if st2 == 200 else 'WARN'}] Immich statistics ({st2}): {stats}")

    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
