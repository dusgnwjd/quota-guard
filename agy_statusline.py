#!/usr/bin/env python3
"""Antigravity CLI (agy) custom statusLine script.

Reads the official JSON status payload from stdin, caches the live `quota` object
atomically for `agy_hook.py`, and prints a compact quota-guard indicator.
"""

from __future__ import annotations

import json
import sys
import time
from typing import Any, Dict

from guard_core import (
    AGY_QUOTA_PATH,
    atomic_write_json,
    format_local_hm,
    is_approved,
    load_config,
    log_event,
    read_agy_quota,
)

RESET = "\x1b[0m"
GREEN = "\x1b[32m"
YELLOW = "\x1b[33m"
RED = "\x1b[1;31m"
CYAN = "\x1b[36m"
DIM = "\x1b[2m"


def save_snapshot(payload: Dict[str, Any]) -> None:
    snapshot = {
        "updated_at": time.time(),
        "version": payload.get("version"),
        "conversation_id": payload.get("conversation_id") or payload.get("session_id"),
        "model": payload.get("model"),
        "plan_tier": payload.get("plan_tier"),
        "agent_state": payload.get("agent_state"),
        "quota": payload.get("quota") if isinstance(payload.get("quota"), dict) else {},
    }
    atomic_write_json(AGY_QUOTA_PATH, snapshot)


def format_line(payload: Dict[str, Any]) -> str:
    cfg = load_config()
    threshold = float(cfg.get("remaining_threshold_percent", 10.0))
    model_info = payload.get("model") if isinstance(payload.get("model"), dict) else {}
    model_name = model_info.get("id") or model_info.get("display_name")

    q = read_agy_quota(model_name=model_name, max_age_seconds=None)
    if not q:
        return f"{DIM}QuotaGuard: 5h 한도 수신 대기 중...{RESET}"

    if not q.get("has_five_hour_bucket"):
        weekly = q.get("weekly")
        if isinstance(weekly, dict):
            return (
                f"{CYAN}QuotaGuard{RESET}: 5h 버킷 없음 | "
                f"주간 잔여 {weekly['remaining_percent']:.1f}%"
            )
        return f"{DIM}QuotaGuard: 활성 5h 버킷 없음{RESET}"

    rem = float(q["remaining_percent"])
    resets_at = q.get("resets_at")
    reset_hm = format_local_hm(resets_at) if resets_at else str(q.get("reset_time_local", "미사용"))
    reset_key = str(q.get("reset_key", ""))
    weekly_rem = q.get("weekly_remaining_percent")
    weekly_part = f" | 주간 잔여 {weekly_rem:.1f}%" if weekly_rem is not None else ""

    if rem <= threshold:
        if is_approved("antigravity", reset_key):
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
        sys.stdout.write(format_line(payload))
        sys.stdout.flush()
        return 0
    except Exception as exc:
        log_event("agy_statusline.log", f"Error: {exc}")
        sys.stdout.write("QuotaGuard: standby")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
