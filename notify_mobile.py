#!/usr/bin/env python3
"""Mobile notification sender for Quota Guard.

Sends a structured Gmail trigger email (to trigger a ChatGPT Event-Triggered Task
that opens a new ChatGPT chat and pushes a mobile notification) using a Windows
DPAPI-encrypted Google App Password stored locally.
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import smtplib
import ssl
import subprocess
import sys
import time
from email.header import Header
from email.message import EmailMessage
from pathlib import Path
from typing import Any, Dict, Optional

from guard_core import (
    BASE_DIR,
    NO_WINDOW,
    STATE_DIR,
    cleanup_scheduled_task,
    find_pythonw_exe,
    format_duration,
    format_local_hm,
    format_local_time,
    get_project_name,
    launch_independent_task,
    load_config,
    load_state,
    log_event,
    save_state,
)

DPAPI_SECRET_PATH = STATE_DIR / "gmail_app_password.dpapi"


def _decrypt_dpapi_secret(path: Path) -> Optional[str]:
    if not path.exists():
        return None
    quoted = "'" + str(path).replace("'", "''") + "'"
    ps = (
        "$ErrorActionPreference = 'Stop'; "
        f"$enc = (Get-Content -Raw -Path {quoted}).Trim(); "
        "$sec = ConvertTo-SecureString $enc; "
        "$bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($sec); "
        "try { [Runtime.InteropServices.Marshal]::PtrToStringAuto($bstr) } "
        "finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr) }"
    )
    proc = subprocess.run(
        ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=NO_WINDOW,
        timeout=15,
    )
    if proc.returncode != 0:
        log_event("notify.log", f"DPAPI decrypt failed: {(proc.stderr or '').strip()}")
        return None
    secret = (proc.stdout or "").strip()
    return secret or None


def get_gmail_app_password() -> Optional[str]:
    env_pw = os.environ.get("QUOTA_GUARD_GMAIL_APP_PASSWORD", "").strip()
    if env_pw:
        return env_pw
    return _decrypt_dpapi_secret(DPAPI_SECRET_PATH)


def build_alert_content(
    tool: str,
    project_name: str,
    cwd: str,
    remaining_percent: float,
    used_percent: float,
    resets_at: int,
    buffer_seconds: int,
    weekly_used_percent: Optional[float] = None,
    session_id: str = "",
    req_id: str = "",
) -> Dict[str, str]:
    cfg = load_config()
    notif_cfg = cfg.get("notifications", {}).get("chatgpt_gmail_trigger", {})
    tag = str(notif_cfg.get("subject_tag", "[QuotaGuard]")).strip() or "[QuotaGuard]"
    tool_label = {"codex": "Codex", "antigravity": "Antigravity", "claude": "Claude Code"}.get(tool, tool)
    req_code = req_id or f"QG-{secrets.token_hex(4).upper()}"

    reset_local = format_local_time(resets_at)
    reset_hm = format_local_hm(resets_at)
    resume_hm = format_local_hm(resets_at + buffer_seconds)
    eta = format_duration(max(0, resets_at - int(time.time())))
    weekly_line = (
        f"- 주간 한도 사용률: {weekly_used_percent:.1f}%\n"
        if weekly_used_percent is not None
        else ""
    )

    subject = (
        f"{tag}[{req_code}] {project_name} 진행 중 {tool_label} 5시간 사용량 "
        f"잔여 {remaining_percent:.1f}% (리셋 {reset_hm})"
    )

    reply_method_2 = (
        "2) ChatGPT 앱 Codex 탭: 원래 프로젝트 스레드에 '리셋 후 재개' 또는 '지금 계속' 입력\n"
        if tool == "codex"
        else (
            "2) PC Claude Code: 승인 팝업 창 클릭 또는 대화창에 '리셋 후 재개' / '지금 계속' 입력\n"
            if tool == "claude"
            else "2) PC Antigravity: 화면의 1클릭 승인 버튼 선택\n"
        )
    )
    body = (
        f"📱 이 메일에 '리셋 후 재개' 또는 '지금 계속'으로 답장하면 집 PC의 {tool_label}가 15초 내로 자동 반영합니다.\n\n"
        f"[QuotaGuard 알림]\n"
        f"{project_name} 프로젝트 진행 중 {tool_label} 5시간 한도가 "
        f"잔여 {remaining_percent:.1f}% (사용 {used_percent:.1f}%)에 도달하여 작업을 일시 중지했습니다.\n\n"
        f"- 도구: {tool_label}\n"
        f"- 프로젝트: {project_name}\n"
        f"- 5시간 한도: 잔여 {remaining_percent:.1f}% (사용 {used_percent:.1f}%)\n"
        f"{weekly_line}"
        f"- 다음 리셋 예정: {reset_local} (약 {eta} 후)\n"
        f"- 자동 재개 시각: {resume_hm}\n"
        f"- 요청 코드: {req_code}\n"
        f"- 경로: {cwd or '(미지정)'}\n"
        f"- 세션 ID: {session_id or '(없음)'}\n\n"
        f"원격 응답 방법 (택 1):\n"
        f"1) Gmail 답장: '리셋 후 재개' / '지금 계속' / '중지 유지'\n"
        f"{reply_method_2}"
    )
    return {"subject": subject, "body": body, "req_id": req_code}


def spawn_imap_watcher(
    tool: str,
    session_id: str,
    resets_at: int,
    cwd: str,
    project_name: str,
    req_id: str,
    reset_key: str = "",
    max_seconds: int = 0,
    dry_run_exec: bool = False,
) -> bool:
    cfg = load_config()
    notif_cfg = cfg.get("notifications", {}).get("chatgpt_gmail_trigger", {})
    if not notif_cfg.get("enable_imap_reply", True):
        return False
    watcher_script = BASE_DIR / "imap_reply_watcher.py"
    if not watcher_script.exists():
        return False

    task_name = f"QuotaGuard_Watcher_{req_id}"
    rk = reset_key or str(int(resets_at))
    args = [
        "-X",
        "utf8",
        f'"{watcher_script}"',
        "--tool",
        tool,
        "--session-id",
        f'"{session_id}"',
        "--resets-at",
        str(int(resets_at)),
        "--reset-key",
        f'"{rk}"',
        "--cwd",
        f'"{cwd or ""}"',
        "--project",
        f'"{project_name}"',
        "--req-id",
        f'"{req_id}"',
        "--self-task-name",
        f'"{task_name}"',
    ]
    if max_seconds > 0:
        args.extend(["--max-seconds", str(max_seconds)])
    if dry_run_exec:
        args.append("--dry-run-exec")

    ok = launch_independent_task(task_name, find_pythonw_exe(), " ".join(args))
    if ok:
        log_event(
            "notify.log",
            f"Launched independent IMAP watcher task={task_name} tool={tool} req_id={req_id} session={session_id}",
        )
    return ok


def should_send_alert(tool: str, session_id: str, reset_key: str) -> bool:
    st = load_state()
    sent = st.get("sent_notifications", {})
    key = f"{tool}:{session_id}:{reset_key}"
    return key not in sent


def mark_alert_sent(tool: str, session_id: str, reset_key: str, channel: str) -> None:
    st = load_state()
    sent = st.setdefault("sent_notifications", {})
    key = f"{tool}:{session_id}:{reset_key}"
    sent[key] = {"sent_at": time.time(), "channel": channel}
    # Keep state compact (retain latest 50 notification keys)
    if len(sent) > 50:
        oldest = sorted(sent.items(), key=lambda kv: float(kv[1].get("sent_at", 0)))[:-50]
        for k, _ in oldest:
            sent.pop(k, None)
    save_state(st)


def send_gmail_trigger(
    subject: str,
    body: str,
    dry_run: bool = False,
) -> Dict[str, Any]:
    cfg = load_config()
    notif_cfg = cfg.get("notifications", {}).get("chatgpt_gmail_trigger", {})
    if not notif_cfg.get("enabled", False) and not dry_run:
        return {"ok": False, "skipped": True, "reason": "chatgpt_gmail_trigger disabled"}

    from_addr = str(notif_cfg.get("gmail_address", "")).strip()
    to_addr = str(notif_cfg.get("recipient_address", "") or from_addr).strip()
    if not from_addr or not to_addr:
        return {"ok": False, "error": "gmail_address is not configured in config.json"}

    if dry_run:
        return {
            "ok": True,
            "dry_run": True,
            "from": from_addr,
            "to": to_addr,
            "subject": subject,
            "body": body,
        }

    app_password = get_gmail_app_password()
    if not app_password:
        msg = "Gmail App Password not found. Run setup_gmail_alert.ps1 first."
        log_event("notify.log", msg)
        return {"ok": False, "error": msg}

    msg_obj = EmailMessage()
    msg_obj["Subject"] = str(Header(subject, "utf-8"))
    msg_obj["From"] = from_addr
    msg_obj["To"] = to_addr
    msg_obj["X-Quota-Guard"] = "1"
    msg_obj.set_content(body, subtype="plain", charset="utf-8")

    last_err: Optional[Exception] = None
    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=20, context=ssl.create_default_context()) as smtp:
            smtp.login(from_addr, app_password)
            smtp.send_message(msg_obj)
        log_event("notify.log", f"Sent Gmail ChatGPT trigger (465) to={to_addr} subject={subject}")
        return {"ok": True, "to": to_addr, "subject": subject, "port": 465}
    except smtplib.SMTPAuthenticationError as exc:
        log_event("notify.log", f"SMTP auth failed: {exc}")
        return {"ok": False, "error": f"Gmail 인증 실패(앱 비밀번호 확인 필요): {exc}"}
    except Exception as exc:
        last_err = exc
        log_event("notify.log", f"SMTP 465 failed ({exc}); retrying via 587 STARTTLS...")

    try:
        with smtplib.SMTP("smtp.gmail.com", 587, timeout=20) as smtp:
            smtp.ehlo()
            smtp.starttls(context=ssl.create_default_context())
            smtp.ehlo()
            smtp.login(from_addr, app_password)
            smtp.send_message(msg_obj)
        log_event("notify.log", f"Sent Gmail ChatGPT trigger (587) to={to_addr} subject={subject}")
        return {"ok": True, "to": to_addr, "subject": subject, "port": 587}
    except Exception as exc:
        log_event("notify.log", f"SMTP 587 fallback failed: {exc} (465 err: {last_err})")
        return {"ok": False, "error": str(exc)}


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(description="Send Quota Guard mobile notification")
    parser.add_argument("--tool", default="codex", choices=["codex", "antigravity", "claude"])
    parser.add_argument("--session-id", default="test-session")
    parser.add_argument("--cwd", default="")
    parser.add_argument("--project", default="")
    parser.add_argument("--remaining", type=float, default=8.0)
    parser.add_argument("--used", type=float, default=92.0)
    parser.add_argument("--resets-at", type=int, default=0)
    parser.add_argument("--reset-key", default="")
    parser.add_argument("--weekly-used", type=float, default=None)
    parser.add_argument("--force", action="store_true", help="Ignore per-window dedup")
    parser.add_argument("--test", action="store_true", help="Send a test alert now")
    parser.add_argument(
        "--live-reply-test",
        action="store_true",
        help="Send a test alert and watch for a live reply for 10 minutes (safe dry-run exec)",
    )
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    cfg = load_config()
    buffer_sec = int(cfg.get("resume_buffer_seconds", 60))
    resets_at = args.resets_at if args.resets_at > 0 else int(time.time()) + 1800
    reset_key = args.reset_key.strip() or str(resets_at)
    project_name = args.project.strip() or get_project_name(args.cwd)

    if not args.test and not args.live_reply_test and not args.force:
        if not should_send_alert(args.tool, args.session_id, reset_key):
            print(json.dumps({"ok": True, "skipped": True, "reason": "already_sent_for_window"}))
            return 0

    content = build_alert_content(
        tool=args.tool,
        project_name=project_name,
        cwd=args.cwd,
        remaining_percent=args.remaining,
        used_percent=args.used,
        resets_at=resets_at,
        buffer_seconds=buffer_sec,
        weekly_used_percent=args.weekly_used,
        session_id=args.session_id,
    )

    if args.test or args.live_reply_test:
        content["subject"] = content["subject"].replace("] ", "] [테스트] ", 1)

    res = send_gmail_trigger(
        subject=content["subject"],
        body=content["body"],
        dry_run=args.dry_run,
    )
    if res.get("ok") and not args.dry_run:
        if args.live_reply_test:
            res["req_id"] = content["req_id"]
            res["imap_watcher_started"] = spawn_imap_watcher(
                tool=args.tool,
                session_id=args.session_id,
                resets_at=resets_at,
                cwd=args.cwd,
                project_name=project_name,
                req_id=content["req_id"],
                reset_key=reset_key,
                max_seconds=600,
                dry_run_exec=True,
            )
        elif not args.test:
            mark_alert_sent(args.tool, args.session_id, reset_key, channel="chatgpt_gmail_trigger")
            res["imap_watcher_started"] = spawn_imap_watcher(
                tool=args.tool,
                session_id=args.session_id,
                resets_at=resets_at,
                cwd=args.cwd,
                project_name=project_name,
                req_id=content["req_id"],
                reset_key=reset_key,
            )
    if args.dry_run:
        res["req_id"] = content["req_id"]

    print(json.dumps(res, ensure_ascii=False))
    return 0 if res.get("ok") or res.get("skipped") else 1


if __name__ == "__main__":
    raise SystemExit(main())
