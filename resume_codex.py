#!/usr/bin/env python3
"""Resume a paused Codex session immediately or after 5-hour quota reset."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import time
from pathlib import Path

from guard_core import NO_WINDOW, find_codex_exe, load_config, load_state, log_event, save_state


def remove_scheduled_task(task_name: str) -> None:
    if not task_name:
        return
    quoted = "'" + task_name.replace("'", "''") + "'"
    try:
        subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-Command",
                f"Unregister-ScheduledTask -TaskName {quoted} -Confirm:$false -ErrorAction SilentlyContinue",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=NO_WINDOW,
            timeout=15,
        )
    except Exception as exc:
        log_event("resume.log", f"Failed to cleanup task {task_name}: {exc}")


def run_codex_resume(
    session_id: str,
    cwd: str,
    mode: str,
    resets_at: int | None,
    task_name: str,
) -> int:
    cfg = load_config()
    codex_cfg = cfg.get("codex", {})
    prompt = (
        codex_cfg.get(
            "continue_prompt",
            "사용자 승인 완료: 5시간 한도 경고 이후에도 직전에 중단한 작업을 계속 진행하세요.",
        )
        if mode == "continue"
        else codex_cfg.get(
            "resume_prompt",
            "5시간 사용량 한도가 리셋되었습니다. 직전에 중단한 작업을 이어서 진행하세요.",
        )
    )

    if mode == "reset" and resets_at:
        wait_sec = (resets_at + 5) - int(time.time())
        if 0 < wait_sec <= 120:
            log_event("resume.log", f"Waiting {wait_sec}s for exact reset boundary...")
            time.sleep(wait_sec)

    codex_exe = find_codex_exe()
    if not codex_exe:
        log_event("resume.log", "ERROR: codex.exe not found.")
        return 1

    valid_cwd = cwd if (cwd and Path(cwd).is_dir()) else None

    # 1. Preferred: queue message directly into the existing Codex thread and resume it
    queue_cmd = [
        codex_exe,
        "queue",
        "--thread",
        session_id,
        "--message",
        prompt,
        "--resume",
    ]
    if valid_cwd:
        queue_cmd.extend(["-C", valid_cwd])

    log_event("resume.log", f"Running ({mode}): {' '.join(queue_cmd)}")
    try:
        proc = subprocess.run(
            queue_cmd,
            cwd=valid_cwd,
            capture_output=True,
            text=True,
            creationflags=NO_WINDOW,
            timeout=60,
        )
        if proc.returncode == 0:
            log_event("resume.log", f"codex queue succeeded for {session_id}: {(proc.stdout or '').strip()}")
            if task_name:
                remove_scheduled_task(task_name)
                st = load_state()
                st.get("scheduled_resumes", {}).pop(task_name, None)
                save_state(st)
            return 0
        log_event(
            "resume.log",
            f"codex queue returned {proc.returncode}: stderr={(proc.stderr or '').strip()} stdout={(proc.stdout or '').strip()}",
        )
    except Exception as exc:
        log_event("resume.log", f"codex queue raised exception: {exc}")

    # 2. Fallback: non-interactive headless resume
    exec_cmd = [codex_exe, "exec", "resume", session_id, prompt]
    log_event("resume.log", f"Fallback running: {' '.join(exec_cmd)}")
    try:
        proc2 = subprocess.run(
            exec_cmd,
            cwd=valid_cwd,
            capture_output=True,
            text=True,
            creationflags=NO_WINDOW,
            timeout=1800,
        )
        log_event(
            "resume.log",
            f"codex exec resume exited {proc2.returncode} for {session_id}",
        )
        if task_name:
            remove_scheduled_task(task_name)
            st = load_state()
            st.get("scheduled_resumes", {}).pop(task_name, None)
            save_state(st)
        return proc2.returncode
    except Exception as exc:
        log_event("resume.log", f"codex exec resume failed: {exc}")
        return 1


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--session-id", required=True)
    parser.add_argument("--cwd", default="")
    parser.add_argument("--mode", choices=["reset", "continue"], default="reset")
    parser.add_argument("--resets-at", type=int, default=None)
    parser.add_argument("--task-name", default="")
    args = parser.parse_args()
    return run_codex_resume(
        session_id=args.session_id,
        cwd=args.cwd,
        mode=args.mode,
        resets_at=args.resets_at,
        task_name=args.task_name,
    )


if __name__ == "__main__":
    raise SystemExit(main())
