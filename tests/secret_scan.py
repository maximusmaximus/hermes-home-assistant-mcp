#!/usr/bin/env python3
"""
Repository Secret Scanner (CI Security Gate).
Fails with exit code 1 if any real API key, Telegram bot token, HA JWT,
GitHub PAT, or private key material is found in tracked/workspace files.
"""
from __future__ import annotations

import os
import re
import sys

SKIP_DIRS = {".git", "__pycache__", ".venv", "venv", "node_modules", ".mypy_cache", ".pytest_cache", "state"}
SKIP_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".ico", ".pdf", ".zip", ".db", ".sqlite", ".pyc"}
SKIP_FILENAMES = {".env", ".env.local"}

PATTERNS = [
    ("Venice API Key", re.compile(r"VENICE_INFERENCE_KEY_[A-Za-z0-9_\-]{12,}")),
    ("Telegram Bot Token", re.compile(r"\b\d{8,12}:AA[A-Za-z0-9_\-]{25,}\b")),
    ("GitHub Classic PAT / OAuth", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b")),
    ("GitHub Fine-Grained PAT", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{30,}\b")),
    ("OpenAI / Anthropic Key", re.compile(r"\bsk-(?:proj-|ant-)?[A-Za-z0-9_\-]{24,}\b")),
    ("JWT / HA Long-Lived Token", re.compile(r"\beyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9\.[A-Za-z0-9_\-]{16,}\.[A-Za-z0-9_\-]{16,}\b")),
    ("Private Key Header", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----")),
    ("Google AI Key", re.compile(r"\bAQ\.[A-Za-z0-9_\-]{30,}\b")),
]


def scan_directory(root: str) -> list[tuple[str, int, str]]:
    findings: list[tuple[str, int, str]] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for fname in filenames:
            if fname in SKIP_FILENAMES or fname.startswith(".env."):
                continue
            _, ext = os.path.splitext(fname)
            if ext.lower() in SKIP_EXTENSIONS:
                continue
            fpath = os.path.join(dirpath, fname)
            rel = os.path.relpath(fpath, root)
            try:
                with open(fpath, "r", encoding="utf-8", errors="ignore") as f:
                    for lineno, line in enumerate(f, 1):
                        for label, regex in PATTERNS:
                            if regex.search(line):
                                findings.append((rel, lineno, label))
            except OSError:
                continue
    return findings


def main() -> int:
    root = sys.argv[1] if len(sys.argv) > 1 else "."
    findings = scan_directory(root)
    if findings:
        print(f"[FAIL] Secret scan detected {len(findings)} potential secret(s):", file=sys.stderr)
        for rel, lineno, label in findings:
            print(f"  - {rel}:{lineno} ({label})", file=sys.stderr)
        return 1
    print(f"[OK] Secret scan passed cleanly for '{os.path.abspath(root)}'.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
