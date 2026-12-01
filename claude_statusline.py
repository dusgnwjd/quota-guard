#!/usr/bin/env python3
"""Claude Code custom statusLine script.

Reads the official Claude Code statusLine JSON from stdin, caches live
`rate_limits` (`five_hour` / `seven_day`) atomically for `claude_hook.py`,
and prints a compact quota-guard indicator.
"""

from __future__ import annotations

import json
import sys
import time
from typing import Any, Dict

from guard_core import (
    CLAUDE_QUOTA_PATH,
    atomic_write_json,
    format_local_hm,
    is_approved,
    load_config,
    log_event,
    read_claude_quota,
    read_json,
)

RESET = "\x1b[0m"
GREEN = "\x1b[32m"
YELLOW = "\x1b[33m"
RED = "\x1b[1;31m"
DIM = "\x1b[2m"


def save_snapshot(payload: Dict[str, Any]) -> None:
    prev = read_json(CLAUDE_QUOTA_PATH, {})
    rl = payload.get("rate_limits")
    # Preserve last known rate_limits if current status refresh hasn't populated them yet
    effective_rl = rl if (isinstance(rl, dict) and rl) else prev.get("rate_limits", {})
    snapshot = {
        "updated_at": time.time(),
        "session_id": payload.get("session_id") or prev.get("session_id", ""),
        "cwd": payload.get("cwd") or prev.get("cwd", ""),
        "model": payload.get("model") or prev.get("model"),
        "rate_limits": effective_rl,
    }
    atomic_write_json(CLAUDE_QUOTA_PATH, snapshot)


def format_line() -> str:
    cfg = load_config()
    threshold = float(cfg.get("remaining_threshold_percent", 10.0))
    q = read_claude_quota(max_age_seconds=None)
    if not q:
        return f"{DIM}QuotaGuard: 5h 한도 수신 대기 중...{RESET}"

    rem = float(q["remaining_percent"])
    resets_at = q.get("resets_at")
    reset_hm = format_local_hm(resets_at) if resets_at else "미사용"
    reset_key = str(q.get("reset_key", ""))
    weekly_used = q.get("weekly_used_percent")
    weekly_part = f" | 주간 사용 {weekly_used:.1f}%" if weekly_used is not None else ""

    if not q.get("is_active", False):
        return f"{GREEN}QuotaGuard 5h 잔여 {rem:.1f}%{RESET} {DIM}(리셋됨{weekly_part}){RESET}"

    if rem <= threshold:
        if is_approved("claude", reset_key):
            return (
                f"{YELLOW}QuotaGuard 5h 잔여 {rem:.1f}% [승인됨 · 리셋 {reset_hm}]{RESET}"
                f"{DIM}{weekly_part}{RESET}"
            )
        return (
            f"{RED}⏸ QuotaGuard 5h 잔여 {rem:.1f}% (임계치 {threshold:.0f}% 이하 · 리셋 {reset_hm}){RESET}"
            f"{weekly_part}"
        )

    color = YELLOW if rem <= max(threshold * 2.0, 20.0) else GREEN
    return (
        f"{color}QuotaGuard 5h 잔여 {rem:.1f}%{RESET} "
        f"{DIM}(리셋 {reset_hm}{weekly_part}){RESET}"
    )


def main() -> int:
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    try:
        raw = sys.stdin.read()
        if not raw.strip():
            sys.stdout.write("QuotaGuard: ready")
            return 0
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            sys.stdout.write("QuotaGuard: ready")
            return 0
        save_snapshot(payload)
        sys.stdout.write(format_line())
        sys.stdout.flush()
        return 0
    except Exception as exc:
        log_event("claude_statusline.log", f"Error: {exc}")
        sys.stdout.write("QuotaGuard: standby")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
