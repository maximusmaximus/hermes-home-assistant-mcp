# Home Assistant + Frigate + Immich MCP Tools Reference

This architecture pairs Home Assistant's official `/api/mcp` integration (up to 61 native Assist, Automation, Config, Energy, Hassio, History, Repairs, Scene, Script, Search, System Health, System Log, and Trace tools on HA 2026+) with the **Unified HA + Frigate + Immich MCP Bridge** (`mcp_server/ha_immich_mcp.py`, 23 extended tools).

---

## Part 1: Native Home Assistant `/api/mcp` Tools (HA Core 2026+)
When configured with **"All LLM APIs"** in Home Assistant Settings → Devices & Services → Model Context Protocol Server, HA natively exposes:
- **Assist & Control**: `homeassistant__GetLiveContext`, `intent__HassTurnOn`, `intent__HassTurnOff`, `light__HassLightSet`, `intent__HassCancelAllTimers`, `llm__GetDateTime`, `assist_satellite__broadcast`, `todo__*`
- **Admin & Diagnostics**: `homeassistant__render_template`, `homeassistant__search_actions`, `homeassistant__call_action`, `automation__list_automations`, `automation__get_config`, `blueprint__*`, `config__*`, `energy__*`, `hassio__get_logs`, `hassio__get_apps`, `history__get_history`, `history__search_statistics`, `repairs__get_issues`, `scene__*`, `script__*`, `search__search`, `system_health__get_system_info`, `system_log__get_entries`, `trace__list_traces`, `trace__get_trace`

---

## Part 2: Unified Bridge Tools (`mcp_server/ha_immich_mcp.py`)

### Home Assistant & Upstream MCP Proxy
| Tool | Purpose | Key Arguments |
| :--- | :--- | :--- |
| `ha_mcp_list_upstream_tools` | Discover all native tools on HA `/api/mcp` | — |
| `ha_mcp_call_upstream_tool` | Invoke any native HA `/api/mcp` tool | `name`, `arguments` |
| `ha_get_overview` | Core version, state, MCP readiness, entity/light/update summary | — |
| `ha_list_entities` | Filter entities by domain, substring query, or state | `domain`, `query`, `state_filter`, `limit` |
| `ha_call_service` | Invoke HA service (confirmation guard on destructive actions) | `domain`, `service`, `service_data`, `confirm_destructive` |
| `ha_get_history` | State history over the past N hours | `entity_id`, `hours` |
| `ha_get_system_logs` | Core error log tail & error/warning counts | `lines` |
| `ha_list_updates` | Pending Core, OS, Supervisor, add-on & HACS updates | — |

### Frigate NVR & AI Vision Digests
| Tool | Purpose | Key Arguments |
| :--- | :--- | :--- |
| `frigate_get_stats` | Version, camera FPS, uptime, detector latency | — |
| `frigate_list_events` | Recent AI-described detections by camera/label/sub_label | `camera`, `label`, `sub_label`, `hours`, `limit` |
| `frigate_get_studio_digest` | 24h & 7d person-aware Studio Activity Digest (`latest_digest.json` + live fallback) | — |

### Immich Media, Face Recognition & Smart Search
| Tool | Purpose | Key Arguments |
| :--- | :--- | :--- |
| `immich_server_info` | Ping, server version, API key readiness, about metadata | — |
| `immich_get_statistics` | Library photo/video counts & storage usage | — |
| `immich_list_people` | Face-recognized people roster | `named_only`, `limit` |
| `immich_smart_search` | Natural-language CLIP semantic search across indexed media | `query`, `size`, `person_ids` |
| `immich_search_metadata` | EXIF metadata search (`make='Frigate AI Vision'`, camera `model`, `query_text`) | `make`, `model`, `query_text`, `size` |
| `immich_list_albums` | Albums & asset counts | — |
| `immich_list_libraries` | External & upload libraries (e.g. Frigate mount) | — |
| `immich_scan_library` | Trigger external library rescan | `library_id` |
| `immich_get_jobs` | ML & indexing job queues (`faceDetection`, `smartSearch`, etc.) | — |

### HA <-> Immich Cross-Reporting & Venice Routing
| Tool | Purpose | Key Arguments |
| :--- | :--- | :--- |
| `ha_immich_unified_report` | Unified HA + Frigate + Immich + Digest + Venice JSON & Telegram Markdown card | — |
| `ha_immich_person_activity_report` | Correlate Frigate person detections, Studio Digest & Immich people/assets | `person`, `hours` |
| `venice_get_model_routing` | Inspect live 5-role Venice.ai model routing matrix (`main_agent`, `fast_ops`, `vision_camera`, `deep_sre`, `e2ee_private`) | `role` |
