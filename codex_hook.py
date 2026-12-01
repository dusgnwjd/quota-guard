#!/usr/bin/env python3
"""Codex lifecycle hook (PostToolUse / UserPromptSubmit) for 5-hour quota guard."""

from __future__ import annotations

import json
import os
import sys
from typing import Any, Dict

from guard_core import (
    approve_window,
    format_duration,
    format_local_hm,
    get_project_name,
    is_approved,
    load_config,
    log_event,
    read_codex_rate_limit,
    schedule_codex_resume,
    spawn_approval_dialog,
    spawn_mobile_notification,
)

APPROVE_KEYWORDS = (
    "지금 계속",
    "계속 진행",
    "그냥 계속",
    "continue anyway",
    "/quota-continue",
)

SCHEDULE_KEYWORDS = (
    "리셋 후 재개",
    "리셋 직후",
    "리셋후 재개",
    "자동 재개",
    "resume after reset",
    "/quota-resume",
)


def emit(obj: Dict[str, Any]) -> int:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False))
    sys.stdout.flush()
    return 0


def handle_hook(payload: Dict[str, Any]) -> Dict[str, Any]:
    cfg = load_config()
    if not cfg.get("enabled", True) or not cfg.get("codex", {}).get("enabled", True):
        return {}

    event_name = str(payload.get("hook_event_name", ""))
    session_id = str(payload.get("session_id", "unknown"))
    transcript_path = payload.get("transcript_path")
    cwd = str(payload.get("cwd", ""))
    prompt_text = str(payload.get("prompt", "")).strip()

    quota = read_codex_rate_limit(transcript_path=transcript_path)
    if not quota:
        return {}

    if not quota.get("is_active", False):
        return {}

    threshold = float(cfg.get("remaining_threshold_percent", 10.0))
    remaining = float(quota["remaining_percent"])
    used = float(quota["used_percent"])
    resets_at = int(quota["resets_at"])
    reset_key = str(quota["reset_key"])
    sec_left = int(quota["seconds_until_reset"])
    weekly_used = quota.get("weekly_used_percent")
    buffer_sec = int(cfg.get("resume_buffer_seconds", 60))

    if remaining > threshold:
        return {}

    reset_hm = format_local_hm(resets_at)
    resume_hm = format_local_hm(resets_at + buffer_sec)
    eta_str = format_duration(sec_left)
    weekly_str = f", 주간 사용 {weekly_used:.1f}%" if weekly_used is not None else ""
    project_name = get_project_name(cwd)

    # UserPromptSubmit: handle explicit approval/schedule phrases before blocking
    if event_name == "UserPromptSubmit":
        lower_prompt = prompt_text.lower()
        if any(k in lower_prompt for k in APPROVE_KEYWORDS):
            approve_window("codex", reset_key, note="chat-user-prompt")
            return {
                "systemMessage": f"✅ [{project_name}] 이번 5시간 창(리셋 {reset_hm}까지) 한도 가드를 해제하고 계속 진행합니다."
            }

        if any(k in lower_prompt for k in SCHEDULE_KEYWORDS):
            dry_run = os.environ.get("QUOTA_GUARD_DRY_RUN") == "1"
            sched = schedule_codex_resume(
                session_id=session_id,
                resets_at=resets_at,
                cwd=cwd,
                dry_run=dry_run,
            )
            if sched.get("ok"):
                return {
                    "decision": "block",
                    "reason": (
                        f"⏰ [{project_name}] 리셋 직후({sched['run_at_local']}) 자동 재개가 예약되었습니다 "
                        f"(작업명: {sched['task_name']}). 현재 턴은 추가 토큰 소모 없이 종료합니다."
                    ),
                }
            return {
                "decision": "block",
                "reason": f"⚠️ 자동 재개 스케줄 등록 실패: {sched.get('error', 'unknown error')}",
            }

        if is_approved("codex", reset_key):
            return {}

        if os.environ.get("QUOTA_GUARD_NO_DIALOG") != "1":
            spawn_approval_dialog(
                tool="codex",
                session_id=session_id,
                remaining_percent=remaining,
                used_percent=used,
                resets_at=resets_at,
                cwd=cwd,
                weekly_used_percent=weekly_used,
                project_name=project_name,
            )
            spawn_mobile_notification(
                tool="codex",
                session_id=session_id,
                remaining_percent=remaining,
                used_percent=used,
                resets_at=resets_at,
                cwd=cwd,
                weekly_used_percent=weekly_used,
                project_name=project_name,
                reset_key=reset_key,
            )

        return {
            "decision": "block",
            "reason": (
                f"⏸ [{project_name}] Codex 5시간 한도 임박: 잔여 {remaining:.1f}% (사용 {used:.1f}%{weekly_str}) | "
                f"리셋 예정 {reset_hm} (약 {eta_str} 후).\n"
                f"화면의 1클릭 승인 창에서 [다음 리셋 직후({resume_hm}) 자동 재개] 또는 [지금 계속 진행]을 클릭하세요.\n"
                f"(창을 닫았다면 대화창에 '리셋 후 재개' 또는 '지금 계속'이라고 입력해도 됩니다.)"
            ),
        }

    # PostToolUse: halt mid-turn cleanly once threshold is crossed
    if event_name == "PostToolUse":
        if is_approved("codex", reset_key):
            return {}

        if os.environ.get("QUOTA_GUARD_NO_DIALOG") != "1":
            spawn_approval_dialog(
                tool="codex",
                session_id=session_id,
                remaining_percent=remaining,
                used_percent=used,
                resets_at=resets_at,
                cwd=cwd,
                weekly_used_percent=weekly_used,
                project_name=project_name,
            )
            spawn_mobile_notification(
                tool="codex",
                session_id=session_id,
                remaining_percent=remaining,
                used_percent=used,
                resets_at=resets_at,
                cwd=cwd,
                weekly_used_percent=weekly_used,
                project_name=project_name,
                reset_key=reset_key,
            )

        log_event(
            "codex_hook.log",
            f"Paused Codex mid-turn project={project_name} session={session_id} remaining={remaining:.1f}% resets_at={resets_at}",
        )
        return {
            "continue": False,
            "stopReason": (
                f"[{project_name}] Codex 5시간 한도 임박 (잔여 {remaining:.1f}%, 리셋 {reset_hm} 예정) — 사용자 승인 대기"
            ),
            "systemMessage": (
                f"⏸ [{project_name}] Codex 5시간 한도 잔여 {remaining:.1f}% (사용 {used:.1f}%{weekly_str}) | "
                f"리셋 예정: {reset_hm} (약 {eta_str} 후).\n"
                f"화면의 1클릭 승인 창에서 [다음 리셋 직후({resume_hm}) 자동 재개] 또는 [지금 계속 진행]을 선택하세요."
            ),
        }

    # Stop: also catch pure-text turns (no tool calls) that cross below threshold
    if event_name == "Stop":
        if is_approved("codex", reset_key):
            return {}

        if os.environ.get("QUOTA_GUARD_NO_DIALOG") != "1":
            spawn_approval_dialog(
                tool="codex",
                session_id=session_id,
                remaining_percent=remaining,
                used_percent=used,
                resets_at=resets_at,
                cwd=cwd,
                weekly_used_percent=weekly_used,
                project_name=project_name,
            )
            spawn_mobile_notification(
                tool="codex",
                session_id=session_id,
                remaining_percent=remaining,
                used_percent=used,
                resets_at=resets_at,
                cwd=cwd,
                weekly_used_percent=weekly_used,
                project_name=project_name,
                reset_key=reset_key,
            )

        log_event(
            "codex_hook.log",
            f"Notified Codex on Stop project={project_name} session={session_id} remaining={remaining:.1f}% resets_at={resets_at}",
        )
        return {
            "systemMessage": (
                f"⏸ [{project_name}] Codex 5시간 한도 잔여 {remaining:.1f}% (사용 {used:.1f}%{weekly_str}) | "
                f"리셋 예정: {reset_hm} (약 {eta_str} 후).\n"
                f"승인 창 또는 모바일 Gmail 답장으로 [리셋 후 재개] / [지금 계속]을 선택하세요."
            )
        }

    return {}


def main() -> int:
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    try:
        raw = sys.stdin.read()
        if not raw.strip():
            return emit({})
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            return emit({})
        result = handle_hook(payload)
        return emit(result)
    except Exception as exc:
        log_event("codex_hook.log", f"Unhandled error: {exc}")
        return emit({})


if __name__ == "__main__":
    raise SystemExit(main())
