# Hermes Home Assistant + Frigate + Immich MCP Agent (`hermes-home-assistant-mcp`)

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Home Assistant](https://img.shields.io/badge/Home%20Assistant-2024.12%2B%20%7C%202026.x-41BDF5?logo=home-assistant)](https://www.home-assistant.io)
[![Model Context Protocol](https://img.shields.io/badge/MCP-Streamable%20HTTP%20%2B%20stdio-orange)](https://modelcontextprotocol.io)
[![Immich](https://img.shields.io/badge/Immich-v2%2B%20%7C%20v3%2B-4250AF)](https://immich.app)
[![Venice.ai](https://img.shields.io/badge/Venice.ai-5--Role%20Auto--Router-7C3AED)](https://venice.ai)

Autonomous **Hermes Agent** and **Unified MCP Bridge** integrating **Home Assistant** (`/api/mcp`), **Frigate NVR AI Vision**, **Immich** (facial recognition, CLIP smart search, EXIF-enriched camera snapshots, external libraries), **Telegram**, and **Venice.ai** multi-role inference with weekly CI/CD model catalog auto-updates.

---

## Architecture Overview

```text
+---------------------------------------------------------------------------------+
| Local Network / Tailscale Mesh                                                  |
|                                                                                 |
|  +-----------------------------+   +--------------------+   +----------------+  |
|  | Home Assistant Core / OS    |   | Frigate NVR        |   | Immich Server  |  |
|  | - Official /api/mcp (61+)   |   | - Camera stats     |   | - Face Recog   |  |
|  | - REST / Supervisor / Logs  |   | - AI descriptions  |   | - CLIP Search  |  |
|  | - AI Vision Studio Digest   |   | - Person crops     |   | - EXIF Index   |  |
|  +--------------+--------------+   +---------+----------+   +-------+--------+  |
|                 |                            |                      |           |
|                 +----------------------------+----------------------+           |
|                                              v                                  |
|                  +---------------------------------------------------+          |
|                  | Unified HA + Frigate + Immich MCP Server          |          |
|                  | mcp_server/ha_immich_mcp.py (HTTP /mcp & --stdio) |          |
|                  | - 23 unified tools + upstream HA /api/mcp proxy   |          |
|                  | - HA <-> Immich person-aware cross-reporting      |          |
|                  +-------------------------+-------------------------+          |
|                                            v                                    |
|                  +---------------------------------------------------+          |
|                  | Autonomous Hermes Agent + Venice.ai 5-Role Router |          |
|                  | - main_agent / fast_ops / vision / deep_sre / e2ee|          |
|                  | - Mobile-first Telegram Kitchen Sink & Inline UX  |          |
|                  +---------------------------------------------------+          |
+---------------------------------------------------------------------------------+
```

---

## Key Features

- **Full Native Home Assistant `/api/mcp` Support**: Compatible with Home Assistant 2026+ **All LLM APIs** (61+ native Assist, Automation, Config, Energy, Hassio, History, Repairs, Scenes, Scripts, System Health, System Log, and Trace tools) with `Mcp-Session-Id` & `2025-03-26` Streamable HTTP handshakes.
- **Unified HA + Frigate + Immich MCP Bridge (`mcp_server/ha_immich_mcp.py`)**: Pure-Python JSON-RPC 2.0 MCP server supporting both Streamable HTTP (`POST /mcp`, `GET /health`) and `--stdio` transport:
  - **Home Assistant**: Overview, filtered entity queries, history, error logs, pending updates, destructive-guarded service execution, and upstream `/api/mcp` tool passthrough.
  - **Frigate NVR**: Live camera FPS/detector stats, AI-described event queries, and 24h/7d Studio Activity Digests.
  - **Immich**: Health/version, library statistics, face-recognized people (`immich_list_people`), CLIP smart search (`immich_smart_search`), EXIF metadata queries (`make="Frigate AI Vision"`), albums, external libraries, on-demand library scans, and ML job queue inspection.
  - **HA <-> Immich Cross-Reporting**: `ha_immich_unified_report` and `ha_immich_person_activity_report` combine HA telemetry, Frigate person events, Studio Digests, and Immich people/assets into structured JSON and mobile-ready Telegram Markdown cards.
- **Venice.ai 5-Role Auto-Router (`bin/venice-model-router.py`)**: Queries the live Venice `/api/v1/models?type=text` catalog, enforces hard capability gates (`supportsFunctionCalling`, `supportsVision`, `supportsReasoning`, `e2ee-*` TEE privacy), and ranks optimal primary + fallback models for `main_agent`, `fast_ops`, `vision_camera`, `deep_sre`, and `e2ee_private`.
- **Weekly GitHub Actions CI/CD**:
  - `.github/workflows/ci.yml`: Cross-platform (Ubuntu + Windows, Python 3.11 & 3.12) syntax validation, full unit test suite, and `tests/secret_scan.py` leak prevention.
  - `.github/workflows/weekly-autoupdate.yml`: Scheduled weekly Venice model catalog refresh & automated verification.
- **Mobile-First Telegram UX**: Persistent bottom Kitchen Sink (`--studio-suite` 8-button or classic 6-button layout), inline action buttons, zero literal `\n` escaping, and 2-step confirmation gates for destructive host/core actions.
- **Multi-Location Anti-Bleed Isolation**: Strict `exposed_entities` server hardening plus local-site agent scoping.

---

## Quick Start

### 1. Enable Official MCP Server in Home Assistant
1. Navigate to **Settings → Devices & Services → Add Integration → Model Context Protocol Server**.
2. Choose **All LLM APIs** (or **Assist** for device-only scope) and finish setup.
3. Generate a Long-Lived Access Token in **User Profile → Security**.

### 2. Configure Environment & Venice Routing
```bash
cp config/config.example.yaml config.yaml
cp config/secrets.env.example .env
# Populate HA_URL, MCP_HOMEASSISTANT_API_KEY, FRIGATE_URL, IMMICH_URL, IMMICH_API_KEY, VENICE_API_KEY

# Refresh live Venice.ai 5-role model routing
python3 bin/venice-model-router.py --output config/model_routing.json
```

### 3. Start the Unified HA + Frigate + Immich MCP Server
```bash
# Streamable HTTP (default: http://127.0.0.1:8790/mcp)
python3 mcp_server/ha_immich_mcp.py --env-file .env

# Or stdio mode for direct MCP clients
python3 mcp_server/ha_immich_mcp.py --env-file .env --stdio
```

### 4. Probe Endpoints & Run Unit Tests
```bash
python3 bin/test-ha-mcp.py \
  --url http://127.0.0.1:8790/mcp \
  --sample-tool ha_immich_unified_report \
  --frigate-url http://<frigate-ip>:5000 \
  --immich-url http://<immich-ip>:2283

python3 -m unittest discover -s tests -v
python3 tests/secret_scan.py .
```

---

## Repository Structure

```text
hermes-home-assistant-mcp/
├── .github/workflows/
│   ├── ci.yml                     # Ubuntu + Windows CI (py_compile, unittest, secret_scan)
│   └── weekly-autoupdate.yml      # Weekly Venice.ai model catalog refresh & verification
├── bin/
│   ├── fleet-ha-health.py         # Core log diagnostics & SQLite database remediation
│   ├── fleet-ha-log-watcher.py    # Periodic log anomaly detector & alert dispatcher
│   ├── ha-lifecycle-monitor.py    # Real-time HA lifecycle watcher & Telegram alerts
│   ├── ha-system-action.py        # Host & Core action dispatcher
│   ├── spawn-ha-agent.sh          # Automated Linux/Podman agent provisioning
│   ├── telegram-menu.py           # Persistent Kitchen Sink & inline Telegram menu utility
│   ├── test-ha-mcp.py             # MCP + Frigate + Immich diagnostic probe
│   └── venice-model-router.py     # Live Venice.ai 5-role model auto-router
├── config/
│   ├── config.example.yaml        # Hermes config template with dual MCP servers
│   ├── model_routing.json         # Weekly-updated Venice.ai 5-role routing table
│   └── secrets.env.example        # Environment template (never commit real secrets)
├── docs/
│   ├── ARCHITECTURE.md            # Protocol specs and system flow
│   └── MCP_TOOLS.md               # Complete native + unified bridge MCP tools reference
├── mcp_server/
│   ├── __init__.py
│   └── ha_immich_mcp.py           # Unified HA + Frigate + Immich + Venice MCP Server
├── skills/
│   ├── home-assistant-lighting/SKILL.md
│   ├── home-assistant-logs/SKILL.md
│   ├── home-assistant-mcp/SKILL.md
│   ├── immich-ha-reporting/SKILL.md
│   └── telegram-interface/SKILL.md
├── souls/ha-agent-soul.md
├── systemd/
└── tests/
    ├── secret_scan.py             # Zero-leak CI security gate
    ├── test_ha_immich_mcp.py      # MCP protocol & cross-reporting unit tests
    ├── test_telegram_menu.py      # Telegram UX & newline sanitization unit tests
    └── test_venice_router.py      # Venice 5-role scoring & capability gate tests
```
