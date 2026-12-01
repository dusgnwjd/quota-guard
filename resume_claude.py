#!/usr/bin/env python3
"""Resume a paused Claude Code session immediately or after 5-hour quota reset."""

from __future__ import annotations

import argparse
import subprocess
import sys
import time
from pathlib import Path

from guard_core import (
    NO_WINDOW,
    cleanup_scheduled_task,
    find_claude_exe,
    load_config,
    load_state,
    log_event,
    save_state,
    show_windows_notification,
)


def run_claude_resume(
    session_id: str,
    cwd: str,
    mode: str,
    resets_at: int | None,
    task_name: str,
) -> int:
    cfg = load_config()
    claude_cfg = cfg.get("claude", {})
    prompt = (
        claude_cfg.get(
            "continue_prompt",
            "사용자 승인 완료: 5시간 한도 경고 이후에도 직전에 중단한 작업을 계속 진행하세요.",
        )
        if mode == "continue"
        else claude_cfg.get(
            "resume_prompt",
            "5시간 사용량 한도가 리셋되었습니다. 직전에 중단한 작업을 이어서 진행하세요.",
        )
    )
    extra_args = claude_cfg.get("resume_extra_args", [])
    if not isinstance(extra_args, list):
        extra_args = []

    if mode == "reset" and resets_at:
        wait_sec = (resets_at + 5) - int(time.time())
        if 0 < wait_sec <= 120:
            log_event("resume_claude.log", f"Waiting {wait_sec}s for exact reset boundary...")
            time.sleep(wait_sec)

    claude_exe = find_claude_exe()
    if not claude_exe:
        log_event("resume_claude.log", "ERROR: claude CLI not found on PATH.")
        return 1

    valid_cwd = cwd if (cwd and Path(cwd).is_dir()) else None
    cmd = [claude_exe, "--resume", session_id]
    for item in extra_args:
        if isinstance(item, str) and item.strip():
            cmd.append(item.strip())
    cmd.extend(["-p", prompt])

    log_event("resume_claude.log", f"Running ({mode}): {' '.join(cmd)}")
    try:
        proc = subprocess.run(
            cmd,
            cwd=valid_cwd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=NO_WINDOW,
            timeout=1800,
        )
        log_event(
            "resume_claude.log",
            f"claude resume exited {proc.returncode} session={session_id}",
        )
        if proc.returncode == 0:
            show_windows_notification(
                "QuotaGuard Claude Code 재개 완료",
                f"세션({session_id[:8]}...) 자동 재개 턴이 완료되었습니다.",
            )
        else:
            err_tail = ((proc.stderr or proc.stdout or "").strip())[-200:]
            log_event("resume_claude.log", f"claude resume error output: {err_tail}")
        return proc.returncode
    except Exception as exc:
        log_event("resume_claude.log", f"claude resume exception: {exc}")
        return 1
    finally:
        if task_name:
            cleanup_scheduled_task(task_name)
            st = load_state()
            st.get("scheduled_resumes", {}).pop(task_name, None)
            save_state(st)


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser()
    parser.add_argument("--session-id", required=True)
    parser.add_argument("--cwd", default="")
    parser.add_argument("--mode", choices=["reset", "continue"], default="reset")
    parser.add_argument("--resets-at", type=int, default=None)
    parser.add_argument("--task-name", default="")
    args = parser.parse_args()
    return run_claude_resume(
        session_id=args.session_id,
        cwd=args.cwd,
        mode=args.mode,
        resets_at=args.resets_at,
        task_name=args.task_name,
    )


if __name__ == "__main__":
    raise SystemExit(main())
