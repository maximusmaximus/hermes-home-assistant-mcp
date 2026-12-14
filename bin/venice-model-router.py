#!/usr/bin/env python3
"""
Venice.ai Multi-Role Model Auto-Router for Home Assistant + Immich MCP Agents.

Queries the live Venice.ai model catalog (`GET /api/v1/models?type=text`),
validates hard capability gates (function calling, vision, reasoning, E2EE TEE),
ranks candidates across five specialized operational lanes, and writes a deterministic
routing table (`config/model_routing.json`) for MCP servers, Hermes agents, and
weekly GitHub Actions CI/CD auto-updates.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from typing import Any

VENICE_API_BASE = os.getenv("VENICE_API_BASE", "https://api.venice.ai/api/v1").rstrip("/")
DEFAULT_TIMEOUT = 20

# Safe static baseline used only when running completely offline without an API key
OFFLINE_FALLBACK_ROUTING: dict[str, dict[str, Any]] = {
    "main_agent": {
        "primary": "deepseek-v4-1-flash-1017-uncensored",
        "fallbacks": ["deepseek-v4-1-flash-1017", "z-ai-glm-5-3-flash"],
        "purpose": "Primary Telegram & MCP conversational orchestrator (1M ctx, tool calling + vision)",
    },
    "fast_ops": {
        "primary": "z-ai-glm-5-3-flash",
        "fallbacks": ["glm-5-3-flash-uncensored", "deepseek-v4-1-flash-1017"],
        "purpose": "Low-latency status cards, Frigate rule evaluation, digests, and log triage",
    },
    "vision_camera": {
        "primary": "qwen-3-8-27b",
        "fallbacks": ["e2ee-qwen3-8-27b", "deepseek-v4-1-flash-1017-uncensored"],
        "purpose": "Camera snapshot inspection, Frigate/Immich person & scene understanding",
    },
    "deep_sre": {
        "primary": "deepseek-v4-pro-0813",
        "fallbacks": ["grok-4-7", "kimi-k3"],
        "purpose": "Deep HA troubleshooting, YAML/automation authoring, and root-cause analysis",
    },
    "e2ee_private": {
        "primary": "e2ee-glm-5-3-flash",
        "fallbacks": ["e2ee-qwen3-8-27b", "e2ee-deepseek-v4-1-flash-1017"],
        "purpose": "Hardware-enclave TEE E2EE failover for sensitive studio/security queries",
    },
}


def _model_price(spec: dict[str, Any]) -> tuple[float, float]:
    pricing = spec.get("pricing") or {}
    in_usd = float((pricing.get("input") or {}).get("usd") or 99.0)
    out_usd = float((pricing.get("output") or {}).get("usd") or 99.0)
    return in_usd, out_usd


def _is_e2ee(model_id: str, spec: dict[str, Any]) -> bool:
    return model_id.startswith("e2ee-") or str(spec.get("privacy", "")).lower() == "e2ee"


def _is_beta_or_deprecated(model_id: str, spec: dict[str, Any]) -> bool:
    if spec.get("offline") is True:
        return True
    low = model_id.lower()
    return any(tag in low for tag in ("deprecated", "legacy", "test-"))


def fetch_venice_models(api_key: str | None = None, api_base: str = VENICE_API_BASE) -> list[dict[str, Any]]:
    """Fetch live text model catalog from Venice.ai."""
    url = f"{api_base}/models?type=text"
    headers = {"Accept": "application/json", "User-Agent": "ha-immich-mcp-venice-router/2.0"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request(url, headers=headers, method="GET")
    with urllib.request.urlopen(req, timeout=DEFAULT_TIMEOUT) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    models = payload.get("data", [])
    if not isinstance(models, list):
        raise ValueError("Unexpected Venice /models payload structure")
    return models


def _summarize_model(m: dict[str, Any]) -> dict[str, Any]:
    spec = m.get("model_spec") or {}
    caps = spec.get("capabilities") or {}
    in_usd, out_usd = _model_price(spec)
    return {
        "id": m.get("id", ""),
        "context_tokens": int(spec.get("availableContextTokens") or 0),
        "function_calling": bool(caps.get("supportsFunctionCalling")),
        "vision": bool(caps.get("supportsVision")),
        "reasoning": bool(caps.get("supportsReasoning")),
        "e2ee": _is_e2ee(m.get("id", ""), spec),
        "traits": list(spec.get("traits") or []),
        "input_usd_per_1m": in_usd,
        "output_usd_per_1m": out_usd,
    }


def score_and_select_roles(models: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """
    Deterministically select primary + fallback Venice models for all 5 operational lanes.
    Hard capability gates are strictly enforced before scoring.
    """
    parsed = [_summarize_model(m) for m in models if m.get("id") and not _is_beta_or_deprecated(m.get("id", ""), m.get("model_spec") or {})]

    def blended_cost(x: dict[str, Any]) -> float:
        return x["input_usd_per_1m"] + 0.35 * x["output_usd_per_1m"]

    # 1. main_agent: function calling required, non-e2ee preferred, >=128k ctx, strong traits & balanced price
    main_pool = [x for x in parsed if x["function_calling"] and not x["e2ee"] and x["context_tokens"] >= 128000]
    main_pool.sort(
        key=lambda x: (
            "function_calling_default" in x["traits"],
            "app_default" in x["traits"] or "default" in x["traits"],
            x["vision"],
            x["reasoning"],
            x["context_tokens"] >= 500000,
            x["input_usd_per_1m"] <= 1.0,
            -blended_cost(x),
        ),
        reverse=True,
    )

    # 2. fast_ops: function calling required, ultra-low cost, >=128k ctx, non-e2ee
    fast_pool = [
        x for x in parsed
        if x["function_calling"] and not x["e2ee"] and x["context_tokens"] >= 128000 and x["input_usd_per_1m"] <= 0.60
    ]
    fast_pool.sort(
        key=lambda x: (
            x["vision"] and x["reasoning"],
            x["context_tokens"] >= 500000,
            -blended_cost(x),
            "uncensored" not in x["id"].lower(),  # prefer base fast flash if same cost
        ),
        reverse=True,
    )

    # 3. vision_camera: vision required, function calling preferred, non-e2ee first
    vision_pool = [x for x in parsed if x["vision"]]
    vision_pool.sort(
        key=lambda x: (
            "default_vision" in x["traits"],
            x["function_calling"],
            x["reasoning"],
            not x["e2ee"],
            x["input_usd_per_1m"] <= 1.5,
            -blended_cost(x),
        ),
        reverse=True,
    )

    # 4. deep_sre: function calling + reasoning required, code/intelligence/reasoning traits prioritized
    sre_pool = [x for x in parsed if x["function_calling"] and x["reasoning"] and not x["e2ee"] and x["context_tokens"] >= 128000]
    sre_pool.sort(
        key=lambda x: (
            "default_code" in x["traits"],
            "most_intelligent" in x["traits"],
            "default_reasoning" in x["traits"],
            x["context_tokens"] >= 500000,
            -blended_cost(x),
        ),
        reverse=True,
    )

    # 5. e2ee_private: strict E2EE hardware enclave + function calling required
    e2ee_pool = [x for x in parsed if x["e2ee"] and x["function_calling"]]
    e2ee_pool.sort(
        key=lambda x: (
            x["vision"] and x["reasoning"],
            x["context_tokens"] >= 200000,
            x["input_usd_per_1m"] <= 1.0,
            -blended_cost(x),
        ),
        reverse=True,
    )

    pools = {
        "main_agent": (main_pool, OFFLINE_FALLBACK_ROUTING["main_agent"]),
        "fast_ops": (fast_pool, OFFLINE_FALLBACK_ROUTING["fast_ops"]),
        "vision_camera": (vision_pool, OFFLINE_FALLBACK_ROUTING["vision_camera"]),
        "deep_sre": (sre_pool, OFFLINE_FALLBACK_ROUTING["deep_sre"]),
        "e2ee_private": (e2ee_pool, OFFLINE_FALLBACK_ROUTING["e2ee_private"]),
    }

    roles: dict[str, dict[str, Any]] = {}
    for role, (pool, fallback) in pools.items():
        if pool:
            primary = pool[0]
            fb_ids = [x["id"] for x in pool[1:4]]
            roles[role] = {
                "primary": primary["id"],
                "fallbacks": fb_ids,
                "purpose": fallback["purpose"],
                "context_tokens": primary["context_tokens"],
                "capabilities": {
                    "function_calling": primary["function_calling"],
                    "vision": primary["vision"],
                    "reasoning": primary["reasoning"],
                    "e2ee": primary["e2ee"],
                },
                "traits": primary["traits"],
                "pricing_usd_per_1m": {
                    "input": primary["input_usd_per_1m"],
                    "output": primary["output_usd_per_1m"],
                },
            }
        else:
            roles[role] = dict(fallback)
    return roles


def build_routing_document(
    models: list[dict[str, Any]] | None = None,
    source: str = "venice_live_api",
    updated_at: str | None = None,
) -> dict[str, Any]:
    roles = score_and_select_roles(models) if models else dict(OFFLINE_FALLBACK_ROUTING)
    return {
        "schema_version": 1,
        "provider": "venice.ai",
        "api_base": VENICE_API_BASE,
        "source": source,
        "catalog_count": len(models) if models else 0,
        "updated_at": updated_at or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "roles": roles,
    }


def load_routing_config(path: str) -> dict[str, Any]:
    if path and os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    return build_routing_document(models=None, source="offline_fallback")


def resolve_role_model(role: str, routing_doc: dict[str, Any] | None = None) -> list[str]:
    """Return ordered [primary, fallback1, ...] model IDs for a role."""
    doc = routing_doc or build_routing_document(models=None, source="offline_fallback")
    roles = doc.get("roles", {})
    entry = roles.get(role) or roles.get("main_agent") or OFFLINE_FALLBACK_ROUTING["main_agent"]
    chain = [entry["primary"]] + list(entry.get("fallbacks", []))
    seen: list[str] = []
    for mid in chain:
        if mid and mid not in seen:
            seen.append(mid)
    return seen


def main() -> int:
    parser = argparse.ArgumentParser(description="Resolve optimal Venice.ai models for HA + Immich MCP roles.")
    parser.add_argument("--output", default="config/model_routing.json", help="Output JSON path")
    parser.add_argument("--api-key", default=os.getenv("VENICE_API_KEY", ""), help="Venice API key (optional if endpoint is public)")
    parser.add_argument("--api-base", default=VENICE_API_BASE, help="Venice API base URL")
    parser.add_argument("--dry-run", action="store_true", help="Print resolved JSON without writing output file")
    parser.add_argument("--offline", action="store_true", help="Use offline static baseline without network calls")
    parser.add_argument("--role", default="", help="Print only the resolved model ID for a single role")
    args = parser.parse_args()

    if args.offline:
        doc = build_routing_document(models=None, source="offline_fallback")
    else:
        try:
            models = fetch_venice_models(api_key=args.api_key or None, api_base=args.api_base)
            doc = build_routing_document(models=models, source="venice_live_api")
        except Exception as exc:
            print(f"[WARN] Could not query Venice API ({exc}); falling back to existing/offline routing.", file=sys.stderr)
            if os.path.exists(args.output):
                doc = load_routing_config(args.output)
            else:
                doc = build_routing_document(models=None, source="offline_fallback")

    if args.role:
        print(resolve_role_model(args.role, doc)[0])
        return 0

    rendered = json.dumps(doc, indent=2) + "\n"
    if args.dry_run:
        print(rendered)
        return 0

    parent = os.path.dirname(os.path.abspath(args.output))
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = f"{args.output}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(rendered)
    os.replace(tmp, args.output)
    print(f"[OK] Wrote Venice model routing ({doc.get('catalog_count', 0)} models evaluated) -> {args.output}")
    for rname, rinfo in doc["roles"].items():
        print(f"  - {rname:14s}: {rinfo['primary']} (fallbacks: {', '.join(rinfo.get('fallbacks', [])[:2])})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
