#!/usr/bin/env python3
"""Antigravity lifecycle hook (PreInvocation / Stop) for 5-hour quota guard.

Uses official quota data cached by `agy_statusline.py` (Antigravity CLI).
When remaining 5-hour quota drops to or below threshold (default 10%), injects a
system instruction so the agent pauses and presents a 1-click `ask_question`
prompt to either schedule automatic resume right after reset or continue now.
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Dict, Optional

from guard_core import (
    approve_window,
    format_duration,
    format_local_hm,
    get_project_name,
    is_approved,
    load_config,
    load_state,
    log_event,
    read_agy_quota,
    save_state,
    spawn_agy_quota_refresh,
    spawn_mobile_notification,
)

APPROVE_PHRASES = (
    "지금 계속",
    "계속 진행",
    "그냥 계속",
    "continue anyway",
    "/quota-continue",
)

SCHEDULE_PHRASES = (
    "다음 리셋 직후",
    "리셋 후 재개",
    "리셋 직후",
    "자동 재개",
    "resume after reset",
)


def emit(obj: Dict[str, Any]) -> int:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False))
    sys.stdout.flush()
    return 0


def _inspect_transcript_decision(
    transcript_path: Optional[str], after_step_idx: int
) -> Optional[str]:
    """Check recent transcript entries after `after_step_idx` for user approval or scheduling."""
    if not transcript_path:
        return None
    p = Path(transcript_path)
    if not p.exists() or not p.is_file():
        return None
    try:
        size = p.stat().st_size
        read_size = min(size, 262144)
        with open(p, "rb") as f:
            if read_size < size:
                f.seek(size - read_size)
                f.readline()
            text = f.read().decode("utf-8", errors="ignore")
        lines = text.splitlines()
        decision: Optional[str] = None
        for line in lines:
            if not line.strip():
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            step_idx = entry.get("step_index")
            if isinstance(step_idx, int) and step_idx < after_step_idx:
                continue
            # Check if schedule tool was already called
            tool_calls = entry.get("tool_calls")
            if isinstance(tool_calls, list):
                for tc in tool_calls:
                    if isinstance(tc, dict) and tc.get("name") == "schedule":
                        return "scheduled"
            # Inspect tool response or user response content
            content = entry.get("content")
            if isinstance(content, str) and content:
                low = content.lower()
                # Check tool response from ask_question
                if any(ph in low for ph in APPROVE_PHRASES):
                    decision = "approved"
                elif any(ph in low for ph in SCHEDULE_PHRASES):
                    decision = "schedule_requested"
        return decision
    except OSError:
        return None


def handle_pre_invocation(payload: Dict[str, Any]) -> Dict[str, Any]:
    cfg = load_config()
    if not cfg.get("enabled", True) or not cfg.get("antigravity", {}).get("enabled", True):
        return {}

    transcript_path = str(payload.get("transcriptPath", ""))
    conversation_id = str(payload.get("conversationId", "default"))
    model_name = payload.get("modelName")
    cwd = str(payload.get("cwd", ""))
    last_user_input = str(payload.get("lastUserInput", "")).strip()
    initial_steps = int(payload.get("initialNumSteps", 0) or 0)

    # Support BOTH Antigravity 2.0 Desktop App and Antigravity CLI (`agy`).
    # In Desktop App (non-CLI), trigger a lightweight, non-blocking hidden `agy`
    # quota refresh adaptively so official 5-hour quota stays fresh with zero
    # window flash and zero token consumption.
    is_cli_surface = "antigravity-cli" in transcript_path.replace("\\", "/").lower()

    max_age = float(cfg.get("agy_quota_max_age_seconds", 900))
    quota = read_agy_quota(model_name=model_name, max_age_seconds=max_age)
    no_bg = os.environ.get("QUOTA_GUARD_NO_DIALOG") == "1"

    if not is_cli_surface and not no_bg:
        if not quota or not quota.get("has_five_hour_bucket"):
            spawn_agy_quota_refresh(min_interval_seconds=20.0)
        else:
            age_s = float(quota.get("age_seconds", 9999))
            rem_now = float(quota.get("remaining_percent", 100.0))
            if rem_now <= 15.0:
                target_interval = 20.0
            elif rem_now <= 30.0:
                target_interval = 60.0
            else:
                target_interval = 180.0
            if age_s >= target_interval:
                spawn_agy_quota_refresh(min_interval_seconds=min(target_interval, 20.0))

    if not quota or not quota.get("has_five_hour_bucket"):
        return {}
    if not quota.get("is_active", True):
        return {}

    threshold = float(cfg.get("remaining_threshold_percent", 10.0))
    remaining = float(quota["remaining_percent"])
    used = float(quota["used_percent"])
    reset_key = str(quota["reset_key"])
    resets_at = quota.get("resets_at")
    sec_left = quota.get("seconds_until_reset")
    buffer_sec = int(cfg.get("resume_buffer_seconds", 60))

    if remaining > threshold:
        return {}

    # Check direct user text approval first
    if any(ph in last_user_input.lower() for ph in APPROVE_PHRASES):
        approve_window("antigravity", reset_key, note="user-input")
        return {}

    if is_approved("antigravity", reset_key):
        return {}

    st = load_state()
    pending_map = st.setdefault("pending_approvals", {})
    pending = pending_map.get(conversation_id)

    if isinstance(pending, dict) and str(pending.get("reset_key")) == reset_key:
        decision = _inspect_transcript_decision(
            transcript_path, int(pending.get("step_idx", 0))
        )
        if decision == "approved":
            approve_window("antigravity", reset_key, note="ask_question-1click")
            return {}
        if decision == "scheduled":
            pending_map.pop(conversation_id, None)
            save_state(st)
            return {}
        if decision == "schedule_requested":
            # Allow this invocation so the agent calls `schedule`
            pending["phase"] = "scheduling"
            save_state(st)
            return {}

        # Avoid duplicate injection while the same prompt/turn is already asking the user
        age = time.time() - float(pending.get("prompted_at", 0))
        same_turn = (
            pending.get("last_user_input") == last_user_input
            and initial_steps <= int(pending.get("step_idx", 0)) + 2
            and age < 300
        )
        if same_turn:
            return {}

    wait_seconds = max(60, int(sec_left or 0) + buffer_sec)
    resume_hm = (
        format_local_hm(int(resets_at) + buffer_sec)
        if resets_at is not None
        else f"{format_duration(wait_seconds)} 후"
    )
    reset_local = quota.get("reset_time_local") or str(quota.get("reset_time", ""))
    eta_str = format_duration(sec_left) if sec_left is not None else "확인 중"
    weekly_rem = quota.get("weekly_remaining_percent")
    weekly_line = (
        f"- 주간 한도 잔여량: {weekly_rem:.1f}%\n" if weekly_rem is not None else ""
    )
    resume_prompt = cfg.get("antigravity", {}).get(
        "resume_prompt",
        "5시간 사용량 한도가 리셋되었습니다. 직전에 중단한 작업을 이어서 진행하세요.",
    )

    pending_map[conversation_id] = {
        "tool": "antigravity",
        "reset_key": reset_key,
        "step_idx": initial_steps,
        "prompted_at": time.time(),
        "phase": "awaiting_user",
        "last_user_input": last_user_input,
    }
    save_state(st)
    project_name = get_project_name(cwd)
    if os.environ.get("QUOTA_GUARD_NO_DIALOG") != "1":
        spawn_mobile_notification(
            tool="antigravity",
            session_id=conversation_id,
            remaining_percent=remaining,
            used_percent=used,
            resets_at=int(resets_at) if resets_at is not None else int(time.time()) + wait_seconds,
            cwd=cwd,
            weekly_used_percent=quota.get("weekly_used_percent"),
            project_name=project_name,
            reset_key=reset_key,
        )
    log_event(
        "agy_hook.log",
        f"Triggered PreInvocation guard project={project_name} conv={conversation_id} bucket={quota.get('bucket_id')} remaining={remaining:.1f}% wait={wait_seconds}s",
    )

    instruction = (
        "[QUOTA_GUARD_TRIGGERED]\n"
        f"Antigravity 5시간 사용량 한도가 잔여 {remaining:.1f}% (사용 {used:.1f}%, 버킷: {quota.get('bucket_id')})로 "
        f"설정 임계치(잔여 {threshold:.0f}% 이하)에 도달했습니다.\n"
        f"- 다음 리셋 예정 시각: {reset_local} (약 {eta_str} 후)\n"
        f"{weekly_line}"
        "\n"
        "반드시 아래 절차만 즉시 수행하고 다른 작업이나 도구 호출은 하지 마세요:\n"
        "1. 현재 5시간 한도 잔여량과 리셋 예정 시각을 사용자에게 1~2줄로 안내한 뒤, "
        "`ask_question` 도구를 호출해 아래 2개 선택지로 승인을 구하세요:\n"
        f"   - \"(Recommended) 다음 리셋 직후({resume_hm}) 자동 재개\"\n"
        "   - \"지금 계속 진행 (이번 5시간 창 재알림 없음)\"\n"
        "2. 사용자가 '다음 리셋 직후 자동 재개'를 선택하면:\n"
        f"   - 즉시 `schedule` 도구를 `DurationSeconds={wait_seconds}`로 호출하고, "
        f"`Prompt`에 \"{resume_prompt}\"와 직전에 중단한 작업 요약(1~2문장)을 함께 넣어 예약한 뒤 턴을 종료하세요.\n"
        "3. 사용자가 '지금 계속 진행'을 선택하면:\n"
        "   - 이번 5시간 창 예외가 자동 기록되므로 즉시 중단한 작업을 이어서 진행하세요."
    )

    return {
        "injectSteps": [
            {
                "systemMessage": {
                    "systemMessage": instruction,
                }
            }
        ]
    }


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
        event_name = payload.get("hookEventName", "")
        if event_name == "PreInvocation":
            return emit(handle_pre_invocation(payload))
        return emit({})
    except Exception as exc:
        log_event("agy_hook.log", f"Unhandled error: {exc}")
        return emit({})


if __name__ == "__main__":
    raise SystemExit(main())
