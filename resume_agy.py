#!/usr/bin/env python3
"""Resume a paused Antigravity CLI (agy) conversation immediately or after 5h reset."""

from __future__ import annotations

import argparse
import subprocess
import sys
import time
from pathlib import Path

from guard_core import (
    NO_WINDOW,
    cleanup_scheduled_task,
    find_agy_exe,
    load_config,
    load_state,
    log_event,
    save_state,
    show_windows_notification,
)


def run_agy_resume(
    conversation_id: str,
    cwd: str,
    mode: str,
    resets_at: int | None,
    task_name: str,
) -> int:
    cfg = load_config()
    agy_cfg = cfg.get("antigravity", {})
    prompt = (
        agy_cfg.get(
            "continue_prompt",
            "사용자 승인 완료: 5시간 한도 경고 이후에도 직전에 중단한 작업을 계속 진행하세요.",
        )
        if mode == "continue"
        else agy_cfg.get(
            "resume_prompt",
            "5시간 사용량 한도가 리셋되었습니다. 직전에 중단한 작업을 이어서 진행하세요.",
        )
    )
    extra_args = agy_cfg.get("resume_extra_args", [])
    if not isinstance(extra_args, list):
        extra_args = []

    if mode == "reset" and resets_at:
        wait_sec = (resets_at + 5) - int(time.time())
        if 0 < wait_sec <= 120:
            log_event("resume_agy.log", f"Waiting {wait_sec}s for exact reset boundary...")
            time.sleep(wait_sec)

    agy_exe = find_agy_exe()
    if not agy_exe:
        log_event("resume_agy.log", "ERROR: agy.exe not found.")
        return 1

    valid_cwd = cwd if (cwd and Path(cwd).is_dir()) else None
    cmd = [agy_exe, "--conversation", conversation_id]
    for item in extra_args:
        if isinstance(item, str) and item.strip():
            cmd.append(item.strip())
    cmd.extend(["-p", prompt])

    log_event("resume_agy.log", f"Running ({mode}): {' '.join(cmd)}")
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
            "resume_agy.log",
            f"agy resume exited {proc.returncode} conv={conversation_id}",
        )
        if proc.returncode == 0:
            show_windows_notification(
                "QuotaGuard Antigravity 재개 완료",
                f"대화({conversation_id[:8]}...) 자동 재개 턴이 완료되었습니다.",
            )
        else:
            err_tail = ((proc.stderr or proc.stdout or "").strip())[-200:]
            log_event("resume_agy.log", f"agy resume error output: {err_tail}")
        return proc.returncode
    except Exception as exc:
        log_event("resume_agy.log", f"agy resume exception: {exc}")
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
    parser.add_argument("--conversation-id", required=True)
    parser.add_argument("--cwd", default="")
    parser.add_argument("--mode", choices=["reset", "continue"], default="reset")
    parser.add_argument("--resets-at", type=int, default=None)
    parser.add_argument("--task-name", default="")
    args = parser.parse_args()
    return run_agy_resume(
        conversation_id=args.conversation_id,
        cwd=args.cwd,
        mode=args.mode,
        resets_at=args.resets_at,
        task_name=args.task_name,
    )


if __name__ == "__main__":
    raise SystemExit(main())
