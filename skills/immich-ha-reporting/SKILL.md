---
name: immich-ha-reporting
description: Cross-report between Home Assistant, Frigate NVR AI Vision, and Immich (people/faces, CLIP smart search, EXIF-enriched camera snapshots, external library scans, and daily/weekly Studio Activity Digests) via the unified HA + Immich MCP bridge.
---

# Home Assistant <-> Frigate <-> Immich Cross-Reporting Skill

Use this skill whenever the user asks about camera activity, recognized people, studio attendance digests, Immich media/albums/libraries, or unified facility health across Home Assistant, Frigate, and Immich.

## Layered AI Vision & Immich Strategy
1. **Detection & AI Vision (Frigate + HA)**: Frigate detects persons/objects and writes AI-described event snapshots and person crops with rich EXIF tags (`Make="Frigate AI Vision"`, `Model=<camera>`, `ImageDescription=<summary>`).
2. **Indexing & Facial Recognition (Immich)**: Immich mounts the Frigate snapshot/recording library read-only, runs facial recognition and CLIP embeddings, and clusters recognized people (`immich_list_people`, `immich_smart_search`, `immich_search_metadata`).
3. **Cross-Reporting Bridge (Unified MCP)**:
   - Call `ha_immich_unified_report` for a complete real-time health + lighting + updates + Frigate cameras + Immich library + 24h/7d digest status card.
   - Call `ha_immich_person_activity_report` with an optional `person` name and `hours` window to correlate Frigate AI descriptions, HA digest attendance counts, and Immich recognized people/assets.
   - Call `immich_scan_library` (after `immich_list_libraries`) when newly exported Frigate snapshots need immediate indexing.

## Venice.ai Inference Model Roles
Consult `venice_get_model_routing` before escalating heavy tasks:
- `main_agent`: Primary multi-tool conversation & orchestration
- `fast_ops`: Fast digest formatting, rule classification, and status summaries
- `vision_camera`: Camera snapshot & scene inspection
- `deep_sre`: Complex HA troubleshooting and YAML/automation authoring
- `e2ee_private`: Hardware-enclave TEE E2EE failover for sensitive security/camera queries

## Safety & Privacy Rules
- Never expose raw API keys, private tokens, or external camera URLs in Telegram messages.
- If `IMMICH_API_KEY` is not yet configured, gracefully report Immich online/version status via `/api/server/ping` and `/api/server/version` and guide the user to generate an API key in Immich User Settings.
- Require explicit confirmation (`confirm_destructive=true`) before invoking destructive HA services (`homeassistant.restart`, `hassio.host_reboot`, `hassio.host_shutdown`).
