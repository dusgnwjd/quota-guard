#!/usr/bin/env python3
"""On-demand lightweight Gmail IMAP reply watcher for remote Codex approval.

Spawned ONLY when Codex pauses near the 5-hour limit and an alert email is sent.
Polls Gmail IMAP gently until:
  1. A valid reply from the user's own Gmail address matching `req_id` arrives, OR
  2. The user already approved/scheduled locally (via PC dialog or Codex Remote), OR
  3. The 5-hour reset window passes.
Then exits immediately (zero idle footprint).
"""

from __future__ import annotations

import argparse
import email
import imaplib
import json
import os
import re
import subprocess
import sys
import time
from email.header import decode_header
from email.utils import parseaddr
from pathlib import Path
from typing import Any, Dict, Optional

from guard_core import (
    BASE_DIR,
    approve_window,
    cleanup_scheduled_task,
    find_pythonw_exe,
    format_local_hm,
    is_approved,
    launch_independent_task,
    load_config,
    load_state,
    log_event,
    save_state,
    schedule_agy_resume,
    schedule_claude_resume,
    schedule_codex_resume,
    show_windows_notification,
)
from notify_mobile import get_gmail_app_password, send_gmail_trigger

RESUME_KEYWORDS = (
    "리셋 후 재개",
    "리셋후 재개",
    "리셋 직후",
    "나중에 재개",
    "자동 재개",
    "예약",
    "resume",
    "schedule",
    "after reset",
    "later",
    "1번",
    "선택 1",
)

CONTINUE_KEYWORDS = (
    "지금 계속",
    "계속 진행",
    "그냥 계속",
    "바로 재개",
    "continue",
    "proceed",
    "now",
    "2번",
    "선택 2",
)

PAUSE_KEYWORDS = (
    "중지 유지",
    "그만",
    "취소",
    "keep paused",
    "cancel",
    "stop",
    "3번",
    "선택 3",
)


def decode_mime_header(value: Optional[str]) -> str:
    if not value:
        return ""
    parts = []
    for chunk, charset in decode_header(value):
        if isinstance(chunk, bytes):
            enc = charset or "utf-8"
            try:
                parts.append(chunk.decode(enc, errors="replace"))
            except LookupError:
                parts.append(chunk.decode("utf-8", errors="replace"))
        else:
            parts.append(str(chunk))
    return "".join(parts)


def extract_plain_body(msg: email.message.Message) -> str:
    if msg.is_multipart():
        for part in msg.walk():
            ctype = part.get_content_type()
            disp = str(part.get("Content-Disposition", "")).lower()
            if ctype == "text/plain" and "attachment" not in disp:
                payload = part.get_payload(decode=True)
                if payload is not None:
                    charset = part.get_content_charset() or "utf-8"
                    try:
                        return payload.decode(charset, errors="replace")
                    except LookupError:
                        return payload.decode("utf-8", errors="replace")
        return ""
    payload = msg.get_payload(decode=True)
    if payload is None:
        return ""
    charset = msg.get_content_charset() or "utf-8"
    try:
        return payload.decode(charset, errors="replace")
    except LookupError:
        return payload.decode("utf-8", errors="replace")


def extract_fresh_reply_text(raw_body: str) -> str:
    """Strip quoted original alert email lines so only the user's new reply is parsed."""
    fresh_lines = []
    quote_boundary_patterns = (
        re.compile(r"^\s*>"),
        re.compile(r"^\s*-{3,}\s*Original Message\s*-{3,}", re.I),
        re.compile(r"^\s*On .+ wrote:\s*$", re.I),
        re.compile(r"^\s*20\d{2}년.*작성:\s*$"),
        re.compile(r"^\s*보낸 사람\s*:"),
        re.compile(r"^\s*From\s*:"),
        re.compile(r"\[QuotaGuard 알림\]"),
    )
    for line in raw_body.splitlines():
        if any(pat.search(line) for pat in quote_boundary_patterns):
            break
        fresh_lines.append(line)
    return "\n".join(fresh_lines).strip()


def parse_reply_command(subject: str, raw_body: str, req_id: str) -> Optional[str]:
    """Return 'RESUME', 'CONTINUE', 'PAUSE', or None if not a valid command for req_id."""
    req_upper = req_id.upper()
    fresh_body = extract_fresh_reply_text(raw_body)
    combined_id_check = f"{subject}\n{raw_body}".upper()
    if req_upper not in combined_id_check:
        return None

    # Prefer explicit command tokens in fresh reply body first, then subject suffix
    subj_clean = re.sub(r"\[QuotaGuard[^\]]*\]", "", subject, flags=re.I)
    subj_clean = re.sub(re.escape(req_id), "", subj_clean, flags=re.I)

    def match_text(text: str) -> Optional[str]:
        low = text.lower()
        # Check explicit uppercase/exact tokens first
        if re.search(r"\bcontinue\b", low) or any(k in low for k in CONTINUE_KEYWORDS):
            if any(k in low for k in RESUME_KEYWORDS) and not any(
                k in low for k in ("지금 계속", "계속 진행", "continue")
            ):
                return "RESUME"
            return "CONTINUE"
        if re.search(r"\bresume\b", low) or any(k in low for k in RESUME_KEYWORDS):
            return "RESUME"
        if any(k in low for k in PAUSE_KEYWORDS):
            return "PAUSE"
        return None

    cmd = match_text(fresh_body)
    if cmd:
        return cmd
    # Fallback to subject only if it looks like an explicit reply header
    if "quotaGuard-reply".lower() in subject.lower():
        return match_text(subj_clean)
    return None


def _already_handled_locally(
    tool: str, session_id: str, resets_at: int, reset_key: str
) -> bool:
    if is_approved(tool, reset_key):
        return True
    st = load_state()
    for task in st.get("scheduled_resumes", {}).values():
        if (
            isinstance(task, dict)
            and task.get("session_id") == session_id
            and int(task.get("run_at_epoch", 0)) >= resets_at
        ):
            return True
    if tool == "antigravity":
        # If user clicked schedule in agy TUI, pending_approvals entry is removed
        pending = st.get("pending_approvals", {}).get(session_id)
        if pending is None and st.get("sent_notifications", {}).get(
            f"antigravity:{session_id}:{reset_key}"
        ):
            # Only exit early if pending approval existed and was resolved
            pass
    return False


def _mark_watcher(req_id: str, active: bool, info: Optional[Dict[str, Any]] = None) -> None:
    st = load_state()
    watchers = st.setdefault("active_watchers", {})
    if active:
        watchers[req_id] = info or {"started_at": time.time(), "pid": os.getpid()}
    else:
        watchers.pop(req_id, None)
    save_state(st)


def execute_remote_command(
    command: str,
    session_id: str,
    resets_at: int,
    cwd: str,
    project_name: str,
    req_id: str,
    tool: str = "codex",
    reset_key: str = "",
    dry_run: bool = False,
) -> Dict[str, Any]:
    cfg = load_config()
    buf = int(cfg.get("resume_buffer_seconds", 60))
    tag = str(
        cfg.get("notifications", {})
        .get("chatgpt_gmail_trigger", {})
        .get("subject_tag", "[QuotaGuard]")
    ).strip() or "[QuotaGuard]"
    tool_label = {"codex": "Codex", "antigravity": "Antigravity", "claude": "Claude Code"}.get(tool, tool)
    rk = reset_key or str(int(resets_at))

    if command == "RESUME":
        if tool == "antigravity":
            res = schedule_agy_resume(
                conversation_id=session_id,
                resets_at=resets_at,
                cwd=cwd,
                buffer_seconds=buf,
                dry_run=dry_run,
            )
        elif tool == "claude":
            res = schedule_claude_resume(
                session_id=session_id,
                resets_at=resets_at,
                cwd=cwd,
                buffer_seconds=buf,
                dry_run=dry_run,
            )
        else:
            res = schedule_codex_resume(
                session_id=session_id,
                resets_at=resets_at,
                cwd=cwd,
                buffer_seconds=buf,
                dry_run=dry_run,
            )
        if res.get("ok"):
            confirm_subj = f"{tag}[확인][{req_id}] {project_name} ({tool_label}) 리셋 직후({res['run_at_local']}) 자동 재개 예약 완료"
            confirm_body = (
                f"[{project_name} / {tool_label}] 원격 응답 확인 완료.\n"
                f"- 동작: 다음 리셋 직후 자동 재개 예약\n"
                f"- 예정 시각: {res['run_at_local']}\n"
                f"- 작업명: {res['task_name']}\n"
                f"- 세션 ID: {session_id}\n"
            )
            send_gmail_trigger(confirm_subj, confirm_body, dry_run=dry_run)
            if not dry_run:
                show_windows_notification(
                    f"QuotaGuard {tool_label} 원격 응답 ({project_name})",
                    f"리셋 직후({res['run_at_local']}) 자동 재개가 예약되었습니다.",
                )
        return {"command": "RESUME", "tool": tool, "result": res}

    if command == "CONTINUE":
        ov = approve_window(tool, rk, note=f"remote-reply:{req_id}")
        if not dry_run:
            if tool == "antigravity":
                resume_script = str(BASE_DIR / "resume_agy.py")
                args = (
                    f'-X utf8 "{resume_script}" --conversation-id "{session_id}" '
                    f'--cwd "{cwd}" --mode continue'
                )
            elif tool == "claude":
                resume_script = str(BASE_DIR / "resume_claude.py")
                args = (
                    f'-X utf8 "{resume_script}" --session-id "{session_id}" '
                    f'--cwd "{cwd}" --mode continue'
                )
            else:
                resume_script = str(BASE_DIR / "resume_codex.py")
                args = (
                    f'-X utf8 "{resume_script}" --session-id "{session_id}" '
                    f'--cwd "{cwd}" --mode continue'
                )
            launch_independent_task(f"QuotaGuard_Continue_{req_id}", find_pythonw_exe(), args)
            show_windows_notification(
                f"QuotaGuard {tool_label} 원격 응답 ({project_name})",
                f"예외 승인 완료! 중단된 {tool_label} 작업을 지금 재개합니다.",
            )
        confirm_subj = f"{tag}[확인][{req_id}] {project_name} ({tool_label}) 예외 승인 및 즉시 작업 재개 완료"
        confirm_body = (
            f"[{project_name} / {tool_label}] 원격 응답 확인 완료.\n"
            f"- 동작: 이번 5시간 창(리셋 {format_local_hm(resets_at)}까지) 예외 승인 및 즉시 재개\n"
            f"- 세션 ID: {session_id}\n"
        )
        send_gmail_trigger(confirm_subj, confirm_body, dry_run=dry_run)
        return {"command": "CONTINUE", "tool": tool, "override": ov}

    confirm_subj = f"{tag}[확인][{req_id}] {project_name} ({tool_label}) 중지 상태 유지"
    confirm_body = f"[{project_name} / {tool_label}] 요청대로 작업을 중지 상태로 유지합니다.\n"
    send_gmail_trigger(confirm_subj, confirm_body, dry_run=dry_run)
    if not dry_run:
        show_windows_notification(
            f"QuotaGuard {tool_label} 원격 응답 ({project_name})",
            f"요청대로 {tool_label} 작업을 중지 상태로 유지합니다.",
        )
    return {"command": "PAUSE", "tool": tool}


def _resolve_target_mailboxes(imap: imaplib.IMAP4_SSL) -> list[str]:
    """Return INBOX plus Gmail's localized \\Sent mailbox (handles self-replies reliably)."""
    boxes = ["INBOX"]
    try:
        typ, raw_list = imap.list()
        if typ == "OK" and raw_list:
            for item in raw_list:
                line = item.decode("utf-8", errors="replace")
                if "\\Sent" in line:
                    m = re.search(r'"([^"]+)"\s*$', line)
                    if m:
                        sent_box = m.group(1)
                        if sent_box not in boxes:
                            boxes.append(sent_box)
    except Exception:
        pass
    return boxes


def poll_once(
    gmail_address: str,
    app_password: str,
    req_id: str,
    seen_keys: set[tuple[str, bytes]],
) -> Optional[str]:
    """Check INBOX and \\Sent for a verified reply containing req_id."""
    expected_addr = gmail_address.strip().lower()
    with imaplib.IMAP4_SSL("imap.gmail.com", 993, timeout=20) as imap:
        imap.login(gmail_address, app_password)
        mailboxes = _resolve_target_mailboxes(imap)
        for box in mailboxes:
            status, _ = imap.select(f'"{box}"', readonly=True)
            if status != "OK":
                continue
            typ, data = imap.uid("search", None, "TEXT", f'"{req_id}"')
            if typ != "OK" or not data or not data[0]:
                continue
            uids = data[0].split()[-15:]
            for uid in reversed(uids):
                key = (box, uid)
                if key in seen_keys:
                    continue
                seen_keys.add(key)
                ftyp, fdata = imap.uid("fetch", uid, "(RFC822)")
                if ftyp != "OK" or not fdata or not isinstance(fdata[0], tuple):
                    continue
                raw_bytes = fdata[0][1]
                msg = email.message_from_bytes(raw_bytes)
                # Ignore our own outbound QuotaGuard alert/confirmation messages
                if msg.get("X-Quota-Guard") == "1":
                    continue
                _, from_email = parseaddr(msg.get("From", ""))
                if from_email.strip().lower() != expected_addr:
                    log_event(
                        "watcher.log",
                        f"Ignored reply with mismatched sender={from_email} req_id={req_id}",
                    )
                    continue
                subject = decode_mime_header(msg.get("Subject"))
                body = extract_plain_body(msg)
                cmd = parse_reply_command(subject, body, req_id)
                if cmd:
                    log_event(
                        "watcher.log",
                        f"Matched verified remote command={cmd} box={box} req_id={req_id} subject={subject}",
                    )
                    return cmd
    return None


def watch_loop(
    session_id: str,
    resets_at: int,
    cwd: str,
    project_name: str,
    req_id: str,
    tool: str = "codex",
    reset_key: str = "",
    max_seconds: int = 0,
    dry_run_exec: bool = False,
    self_task_name: str = "",
) -> int:
    cfg = load_config()
    notif_cfg = cfg.get("notifications", {}).get("chatgpt_gmail_trigger", {})
    if not notif_cfg.get("enabled", False) or not notif_cfg.get("enable_imap_reply", True):
        return 0

    gmail_address = str(notif_cfg.get("gmail_address", "")).strip()
    app_password = get_gmail_app_password()
    if not gmail_address or not app_password:
        log_event("watcher.log", "Missing Gmail address or DPAPI app password; exiting watcher.")
        return 1

    rk = reset_key or str(int(resets_at))
    poll_interval = max(8, int(notif_cfg.get("imap_poll_interval_seconds", 15)))
    buf = int(cfg.get("resume_buffer_seconds", 60))
    deadline = min(int(resets_at) + buf, int(time.time()) + 5 * 3600 + 300)
    if max_seconds > 0:
        deadline = min(deadline, int(time.time()) + max_seconds)

    _mark_watcher(
        req_id,
        active=True,
        info={
            "pid": os.getpid(),
            "tool": tool,
            "session_id": session_id,
            "resets_at": resets_at,
            "reset_key": rk,
            "project_name": project_name,
            "started_at": time.time(),
            "deadline": deadline,
        },
    )
    log_event(
        "watcher.log",
        f"Started IMAP reply watcher tool={tool} req_id={req_id} project={project_name} session={session_id} deadline={format_local_hm(deadline)} dry_run_exec={dry_run_exec}",
    )

    seen_keys: set[tuple[str, bytes]] = set()
    try:
        while time.time() < deadline:
            if not dry_run_exec and _already_handled_locally(tool, session_id, resets_at, rk):
                log_event(
                    "watcher.log",
                    f"Session already handled locally; stopping watcher tool={tool} req_id={req_id}",
                )
                return 0
            try:
                cmd = poll_once(gmail_address, app_password, req_id, seen_keys)
                if cmd:
                    if dry_run_exec:
                        tag = str(notif_cfg.get("subject_tag", "[QuotaGuard]")).strip() or "[QuotaGuard]"
                        tool_label = {"codex": "Codex", "antigravity": "Antigravity", "claude": "Claude Code"}.get(tool, tool)
                        send_gmail_trigger(
                            f"{tag}[확인][{req_id}] 테스트 원격 응답({tool_label}/{cmd}) 수신 성공!",
                            f"[{project_name} / {tool_label}] 폰 답장 '{cmd}' 명령을 집 PC가 정상 수신했습니다. (테스트 모드라 실제 예약/재개는 건너뜀)\n",
                            dry_run=False,
                        )
                        show_windows_notification(
                            f"QuotaGuard {tool_label} 원격 응답 수신 ({project_name})",
                            f"폰 답장 '{cmd}' 명령이 정상 수신되었습니다! (테스트 모드)",
                        )
                    else:
                        execute_remote_command(
                            command=cmd,
                            session_id=session_id,
                            resets_at=resets_at,
                            cwd=cwd,
                            project_name=project_name,
                            req_id=req_id,
                            tool=tool,
                            reset_key=rk,
                        )
                    return 0
            except Exception as exc:
                log_event("watcher.log", f"IMAP poll error (retrying): {exc}")
            time.sleep(poll_interval)
        log_event("watcher.log", f"Watcher reached reset deadline and exited tool={tool} req_id={req_id}")
        return 0
    finally:
        _mark_watcher(req_id, active=False)
        if self_task_name:
            cleanup_scheduled_task(self_task_name)


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="Quota Guard on-demand IMAP reply watcher")
    parser.add_argument("--tool", default="codex", choices=["codex", "antigravity", "claude"])
    parser.add_argument("--session-id", required=True)
    parser.add_argument("--resets-at", required=True, type=int)
    parser.add_argument("--reset-key", default="")
    parser.add_argument("--cwd", default="")
    parser.add_argument("--project", default="현재 작업")
    parser.add_argument("--req-id", required=True)
    parser.add_argument("--max-seconds", type=int, default=0)
    parser.add_argument("--dry-run-exec", action="store_true")
    parser.add_argument("--self-task-name", default="")
    args = parser.parse_args()
    return watch_loop(
        session_id=args.session_id,
        resets_at=args.resets_at,
        cwd=args.cwd,
        project_name=args.project,
        req_id=args.req_id,
        tool=args.tool,
        reset_key=args.reset_key,
        max_seconds=args.max_seconds,
        dry_run_exec=args.dry_run_exec,
        self_task_name=args.self_task_name,
    )


if __name__ == "__main__":
    raise SystemExit(main())
