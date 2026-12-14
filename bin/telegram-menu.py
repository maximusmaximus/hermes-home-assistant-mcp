#!/usr/bin/env python3
"""
Telegram Interactive Menu & Button Dispatcher.
Supports:
1. Persistent Bottom Reply Keyboards ("Kitchen Sink" navigation pinned to screen)
2. Full HA + Frigate + Immich + Venice Studio Suite keyboard (--studio-suite)
3. Interactive Inline Button Cards (Contextual actions and sub-menus)
4. Zero literal slash-n escaping & Markdown-to-plain fail-safe delivery
"""
from __future__ import annotations

import argparse
import os
import sys
import requests

DEFAULT_PERSISTENT_BUTTONS = [
    ["💡 Lights & Zones", "🌡️ Climate & Sensors"],
    ["⚡ Power & Switches", "🖥️ System Actions"],
    ["🎬 Scenes & Presets", "🛡️ MCP Security & Health"],
]

STUDIO_SUITE_PERSISTENT_BUTTONS = [
    ["🏥 HA Status", "💡 Lights & Zones"],
    ["📷 Frigate & Cams", "🖼️ Immich & People"],
    ["📊 Studio Digest", "🖥️ System Actions"],
    ["🤖 Venice Models", "🔄 Watchdog Check"],
]


def unescape_text(text: str) -> str:
    """
    Decodes literal escape sequences (like \\n, \\r, \\t) passed through CLI shells
    or agent environments so that Telegram receives genuine line breaks rather than
    literal visible slashes.
    """
    if not text:
        return text
    for _ in range(3):
        if r"\n" not in text and r"\r" not in text and r"\t" not in text:
            break
        text = text.replace(r"\r\n", "\n").replace(r"\n", "\n").replace(r"\r", "\n").replace(r"\t", "\t")
    return text


def load_tg_secrets() -> tuple[str | None, str]:
    token = os.getenv("TELEGRAM_BOT_TOKEN")
    chat_id = os.getenv("TELEGRAM_ALLOWED_USERS", "").split(",")[0].strip()
    env_candidates = [
        ".env",
        "config/.env",
        "/opt/fleet/agents/ha-agent/.env",
        "/opt/fleet/secrets.env",
    ]
    for p in env_candidates:
        if os.path.exists(p):
            try:
                with open(p, encoding="utf-8") as fh:
                    for line in fh:
                        line = line.strip()
                        if line.startswith("TELEGRAM_BOT_TOKEN=") and not token:
                            token = line.split("=", 1)[1].strip().strip("\"'")
                        elif line.startswith("TELEGRAM_ALLOWED_USERS=") and not chat_id:
                            chat_id = line.split("=", 1)[1].strip().strip("\"'").split(",")[0].strip()
            except Exception:
                pass
    return token, chat_id


def parse_args():
    default_token, default_chat = load_tg_secrets()
    parser = argparse.ArgumentParser(description="Send interactive Telegram button menus.")
    parser.add_argument("--token", default=default_token, help="Telegram bot token")
    parser.add_argument("--chat-id", default=default_chat, help="Target chat ID")
    parser.add_argument("--title", default="", help="Header / Title in bold")
    parser.add_argument("--subtitle", default="", help="Optional descriptive text")
    parser.add_argument("--button", action="append", default=[], help="Inline button: 'Label' or 'Label:callback_data' or 'Label:https://url'")
    parser.add_argument("--cols", type=int, default=2, help="Columns per inline button row (default: 2)")
    parser.add_argument("--persistent", action="store_true", help="Send a persistent bottom reply keyboard menu")
    parser.add_argument("--studio-suite", action="store_true", help="Use full HA + Frigate + Immich + Venice 8-button persistent menu")
    parser.add_argument("--custom-persistent", action="append", default=[], help="Row of persistent buttons separated by commas")
    parser.add_argument("--system-actions", action="store_true", help="Send pre-configured System Actions menu")
    return parser.parse_args()


def build_inline_keyboard(buttons: list[str], cols: int = 2) -> dict:
    rows = []
    current_row = []
    for btn in buttons:
        if ":" in btn and not btn.startswith("http://") and not btn.startswith("https://"):
            parts = btn.split(":", 1)
            label = unescape_text(parts[0].strip())
            target = parts[1].strip()
        else:
            label = unescape_text(btn.strip())
            target = label

        if target.startswith("http://") or target.startswith("https://"):
            btn_obj = {"text": label, "url": target}
        else:
            btn_obj = {"text": label, "callback_data": target.encode("utf-8")[:64].decode("utf-8", "ignore")}

        current_row.append(btn_obj)
        if len(current_row) >= cols:
            rows.append(current_row)
            current_row = []

    if current_row:
        rows.append(current_row)
    return {"inline_keyboard": rows}


def build_persistent_keyboard(custom_rows: list[str] | None = None, studio_suite: bool = False) -> dict:
    if custom_rows:
        keyboard = []
        for r in custom_rows:
            keyboard.append([{"text": unescape_text(item.strip())} for item in r.split(",") if item.strip()])
    else:
        preset = STUDIO_SUITE_PERSISTENT_BUTTONS if studio_suite else DEFAULT_PERSISTENT_BUTTONS
        keyboard = [[{"text": unescape_text(btn)} for btn in row] for row in preset]

    return {
        "keyboard": keyboard,
        "resize_keyboard": True,
        "is_persistent": True,
    }


def send_telegram_payload(token: str, payload: dict) -> dict:
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    r = requests.post(url, json=payload, timeout=12)
    res = r.json()
    if not res.get("ok") and payload.get("parse_mode"):
        # Fail-safe retry without Markdown parse_mode if formatting entities caused rejection
        fallback = dict(payload)
        fallback.pop("parse_mode", None)
        r2 = requests.post(url, json=fallback, timeout=12)
        res = r2.json()
    return res


def main():
    args = parse_args()
    token = args.token
    chat_id = args.chat_id

    if not token or not chat_id:
        print("Error: Missing bot token or chat ID.", file=sys.stderr)
        sys.exit(1)

    if args.system_actions:
        if not args.title:
            args.title = "🖥️ *System Actions & Host Controls*"
        if not args.subtitle:
            args.subtitle = "Select an operation for Home Assistant, Immich, or the Agent environment.\nDestructive actions will request confirmation."
        args.button = [
            "🔄 Restart HA Core:action_restart_ha",
            "🔌 Reboot HA Host:action_reboot_host",
            "🛑 Shut Down Host:action_shutdown_host",
            "⚙️ Reload All YAML:action_reload_yaml",
            "🖼️ Scan Immich Lib:action_immich_scan",
            "🏥 System Health:action_system_status",
        ]

    title = unescape_text(args.title)
    text_parts = [title] if title else []
    if args.subtitle:
        text_parts.append(unescape_text(args.subtitle))
    message_text = "\n\n".join(text_parts) if text_parts else "Please select an option:"

    payload = {
        "chat_id": chat_id,
        "text": message_text,
        "parse_mode": "Markdown",
    }

    if args.persistent or args.studio_suite:
        payload["reply_markup"] = build_persistent_keyboard(args.custom_persistent, studio_suite=args.studio_suite)
    elif args.button:
        payload["reply_markup"] = build_inline_keyboard(args.button, cols=args.cols)

    try:
        res = send_telegram_payload(token, payload)
        if res.get("ok"):
            print(f"Success: Message sent (ID: {res['result']['message_id']})")
        else:
            print(f"Telegram API Error: {res}", file=sys.stderr)
            sys.exit(1)
    except Exception as e:
        print(f"Request Error: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
