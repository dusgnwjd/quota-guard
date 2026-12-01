#!/usr/bin/env python3
"""Automated end-to-end tests for Codex and Antigravity 5-hour quota guard."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
PYTHON = sys.executable


def run_script(
    script_name: str,
    stdin_obj: dict | None = None,
    extra_env: dict[str, str] | None = None,
    args: list[str] | None = None,
) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["QUOTA_GUARD_NO_DIALOG"] = "1"
    env["QUOTA_GUARD_DRY_RUN"] = "1"
    if extra_env:
        env.update(extra_env)
    cmd = [PYTHON, str(BASE_DIR / script_name)] + (args or [])
    stdin_str = json.dumps(stdin_obj, ensure_ascii=False) if stdin_obj is not None else ""
    return subprocess.run(
        cmd,
        input=stdin_str,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=20,
    )


class QuotaGuardTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self.tmp.name)
        # Backup real state.json and agy-quota.json if present
        self.state_path = BASE_DIR / "state" / "state.json"
        self.state_backup = self.state_path.read_bytes() if self.state_path.exists() else None
        if self.state_path.exists():
            self.state_path.unlink()

    def tearDown(self) -> None:
        if self.state_backup is not None:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            self.state_path.write_bytes(self.state_backup)
        elif self.state_path.exists():
            self.state_path.unlink()
        self.tmp.cleanup()

    def _write_codex_rollout(
        self, used_pct: float, resets_at: int, weekly_pct: float = 40.0, name: str = "rollout-test.jsonl"
    ) -> Path:
        p = self.tmp_dir / name
        event = {
            "timestamp": "2026-12-01T06:00:00Z",
            "type": "event_msg",
            "payload": {
                "type": "token_count",
                "rate_limits": {
                    "limit_id": "codex",
                    "primary": {
                        "used_percent": used_pct,
                        "window_minutes": 300,
                        "resets_at": resets_at,
                    },
                    "secondary": {
                        "used_percent": weekly_pct,
                        "window_minutes": 10080,
                        "resets_at": resets_at + 500000,
                    },
                    "plan_type": "plus",
                },
            },
        }
        p.write_text(json.dumps(event) + "\n", encoding="utf-8")
        return p

    def test_json_configs_valid_utf8_no_bom(self) -> None:
        required_files = [BASE_DIR / "config.example.json"]
        optional_files = [
            BASE_DIR / "config.json",
            Path.home() / ".codex" / "hooks.json",
            Path.home() / ".gemini" / "config" / "hooks.json",
            Path.home() / ".gemini" / "antigravity-cli" / "settings.json",
            Path.home() / ".claude" / "settings.json",
        ]
        for fp in required_files:
            self.assertTrue(fp.exists(), f"Missing {fp}")
            raw = fp.read_bytes()
            self.assertFalse(raw.startswith(b"\xef\xbb\xbf"), f"UTF-8 BOM found in {fp}")
            json.loads(raw.decode("utf-8"))
        for fp in optional_files:
            if not fp.exists():
                continue
            raw = fp.read_bytes()
            self.assertFalse(raw.startswith(b"\xef\xbb\xbf"), f"UTF-8 BOM found in {fp}")
            json.loads(raw.decode("utf-8"))

    def test_codex_post_tool_use_threshold_override_and_next_window(self) -> None:
        future_reset = int(time.time()) + 2400

        # 1. Above threshold (remaining 15% > 10%) -> allow
        f_ok = self._write_codex_rollout(used_pct=85.0, resets_at=future_reset, name="rollout-ok.jsonl")
        res = run_script(
            "codex_hook.py",
            {
                "hook_event_name": "PostToolUse",
                "session_id": "sess-1",
                "transcript_path": str(f_ok),
                "cwd": str(self.tmp_dir),
            },
            extra_env={"QUOTA_GUARD_CODEX_FILE": str(f_ok)},
        )
        self.assertEqual(res.returncode, 0)
        self.assertEqual(json.loads(res.stdout), {})

        # 2. Below threshold (remaining 8% <= 10%) -> halt turn (continue: false)
        f_low = self._write_codex_rollout(used_pct=92.0, resets_at=future_reset, name="rollout-low.jsonl")
        res2 = run_script(
            "codex_hook.py",
            {
                "hook_event_name": "PostToolUse",
                "session_id": "sess-1",
                "transcript_path": str(f_low),
                "cwd": str(self.tmp_dir),
            },
            extra_env={"QUOTA_GUARD_CODEX_FILE": str(f_low)},
        )
        out2 = json.loads(res2.stdout)
        self.assertIs(out2.get("continue"), False)
        self.assertIn("8.0%", out2.get("systemMessage", ""))

        # 3. Expired window (resets_at in the past) -> allow
        f_exp = self._write_codex_rollout(
            used_pct=99.0, resets_at=int(time.time()) - 60, name="rollout-exp.jsonl"
        )
        res_exp = run_script(
            "codex_hook.py",
            {
                "hook_event_name": "PostToolUse",
                "session_id": "sess-1",
                "transcript_path": str(f_exp),
                "cwd": str(self.tmp_dir),
            },
            extra_env={"QUOTA_GUARD_CODEX_FILE": str(f_exp)},
        )
        self.assertEqual(json.loads(res_exp.stdout), {})

        # 4. Approve current window via UserPromptSubmit "지금 계속"
        res_app = run_script(
            "codex_hook.py",
            {
                "hook_event_name": "UserPromptSubmit",
                "session_id": "sess-1",
                "transcript_path": str(f_low),
                "cwd": str(self.tmp_dir),
                "prompt": "지금 계속 진행해",
            },
            extra_env={"QUOTA_GUARD_CODEX_FILE": str(f_low)},
        )
        out_app = json.loads(res_app.stdout)
        self.assertNotIn("decision", out_app)
        self.assertIn("해제", out_app.get("systemMessage", ""))

        # 5. Same window now passes PostToolUse even with +/-1s backend resets_at jitter
        f_jitter = self._write_codex_rollout(
            used_pct=96.0, resets_at=future_reset - 1, name="rollout-jitter.jsonl"
        )
        res_pass = run_script(
            "codex_hook.py",
            {
                "hook_event_name": "PostToolUse",
                "session_id": "sess-1",
                "transcript_path": str(f_jitter),
                "cwd": str(self.tmp_dir),
            },
            extra_env={"QUOTA_GUARD_CODEX_FILE": str(f_jitter)},
        )
        self.assertEqual(json.loads(res_pass.stdout), {})

        # 6. Next 5h window resets_at -> guard activates again automatically
        f_next = self._write_codex_rollout(
            used_pct=91.0, resets_at=future_reset + 18000, name="rollout-next.jsonl"
        )
        res_next = run_script(
            "codex_hook.py",
            {
                "hook_event_name": "PostToolUse",
                "session_id": "sess-1",
                "transcript_path": str(f_next),
                "cwd": str(self.tmp_dir),
            },
            extra_env={"QUOTA_GUARD_CODEX_FILE": str(f_next)},
        )
        self.assertIs(json.loads(res_next.stdout).get("continue"), False)

    def test_codex_user_prompt_schedule_keyword(self) -> None:
        future_reset = int(time.time()) + 1800
        f_low = self._write_codex_rollout(used_pct=93.0, resets_at=future_reset)
        res = run_script(
            "codex_hook.py",
            {
                "hook_event_name": "UserPromptSubmit",
                "session_id": "sess-sched",
                "transcript_path": str(f_low),
                "cwd": str(self.tmp_dir),
                "prompt": "리셋 후 재개해줘",
            },
            extra_env={"QUOTA_GUARD_CODEX_FILE": str(f_low)},
        )
        out = json.loads(res.stdout)
        self.assertEqual(out.get("decision"), "block")
        self.assertIn("예약되었습니다", out.get("reason", ""))

    def test_antigravity_pre_invocation_1click_flow(self) -> None:
        quota_file = self.tmp_dir / "agy-quota.json"
        reset_epoch = int(time.time()) + 1800
        reset_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(reset_epoch))
        quota_payload = {
            "updated_at": time.time(),
            "model": {"id": "Gemini 4 Neon (High)"},
            "quota": {
                "3p-5h": {
                    "remaining_fraction": 0.05,
                    "reset_time": reset_iso,
                    "reset_in_seconds": 1200,
                },
                "3p-weekly": {
                    "remaining_fraction": 0.90,
                    "reset_time": "2026-12-07T09:09:39Z",
                    "reset_in_seconds": 520000,
                },
                "gemini-5h": {
                    "remaining_fraction": 0.08,
                    "reset_time": reset_iso,
                    "reset_in_seconds": 1800,
                },
                "gemini-weekly": {
                    "remaining_fraction": 0.72,
                    "reset_time": "2026-12-08T00:00:00Z",
                    "reset_in_seconds": 500000,
                },
            },
        }
        quota_file.write_text(json.dumps(quota_payload), encoding="utf-8")

        # 1. Antigravity 2.0 Desktop App surface SHOULD also trigger 1-click guard!
        app_transcript = self.tmp_dir / "antigravity" / "transcript.jsonl"
        app_transcript.parent.mkdir(parents=True, exist_ok=True)
        app_transcript.write_text("", encoding="utf-8")
        app_res = run_script(
            "agy_hook.py",
            {
                "hookEventName": "PreInvocation",
                "conversationId": "conv-app",
                "transcriptPath": str(app_transcript),
                "modelName": "gemini-4-neon-high",
                "lastUserInput": "work",
                "initialNumSteps": 5,
            },
            extra_env={"QUOTA_GUARD_AGY_FILE": str(quota_file)},
        )
        app_out = json.loads(app_res.stdout)
        self.assertEqual(len(app_out.get("injectSteps", [])), 1)
        self.assertIn("QUOTA_GUARD_TRIGGERED", app_out["injectSteps"][0]["systemMessage"]["systemMessage"])

        # 2. Antigravity CLI surface -> injects QUOTA_GUARD_TRIGGERED ask_question prompt
        cli_transcript = self.tmp_dir / "antigravity-cli" / "transcript.jsonl"
        cli_transcript.parent.mkdir(parents=True, exist_ok=True)
        cli_transcript.write_text("", encoding="utf-8")

        cli_res = run_script(
            "agy_hook.py",
            {
                "hookEventName": "PreInvocation",
                "conversationId": "conv-cli",
                "transcriptPath": str(cli_transcript),
                "modelName": "gemini-4-neon-high",
                "lastUserInput": "refactor module",
                "initialNumSteps": 5,
            },
            extra_env={"QUOTA_GUARD_AGY_FILE": str(quota_file)},
        )
        out = json.loads(cli_res.stdout)
        steps = out.get("injectSteps", [])
        self.assertEqual(len(steps), 1)
        msg = steps[0]["systemMessage"]["systemMessage"]
        self.assertIn("QUOTA_GUARD_TRIGGERED", msg)
        self.assertIn("ask_question", msg)
        self.assertIn("schedule", msg)

        # 3. Duplicate PreInvocation on same turn -> no duplicate injection
        cli_dup = run_script(
            "agy_hook.py",
            {
                "hookEventName": "PreInvocation",
                "conversationId": "conv-cli",
                "transcriptPath": str(cli_transcript),
                "modelName": "gemini-4-neon-high",
                "lastUserInput": "refactor module",
                "initialNumSteps": 6,
            },
            extra_env={"QUOTA_GUARD_AGY_FILE": str(quota_file)},
        )
        self.assertEqual(json.loads(cli_dup.stdout), {})

        # 4. User clicks "지금 계속 진행" in ask_question -> transcript logs answer -> auto-approved!
        cli_transcript.write_text(
            json.dumps(
                {
                    "step_index": 6,
                    "source": "tool",
                    "content": "A1: 지금 계속 진행 (이번 5시간 창 재알림 없음)",
                }
            )
            + "\n",
            encoding="utf-8",
        )
        cli_after = run_script(
            "agy_hook.py",
            {
                "hookEventName": "PreInvocation",
                "conversationId": "conv-cli",
                "transcriptPath": str(cli_transcript),
                "modelName": "gemini-4-neon-high",
                "lastUserInput": "refactor module",
                "initialNumSteps": 7,
            },
            extra_env={"QUOTA_GUARD_AGY_FILE": str(quota_file)},
        )
        self.assertEqual(json.loads(cli_after.stdout), {})

        # Verify override persisted for gemini-5h on a brand new turn...
        cli_new_turn = run_script(
            "agy_hook.py",
            {
                "hookEventName": "PreInvocation",
                "conversationId": "conv-cli",
                "transcriptPath": str(cli_transcript),
                "modelName": "gemini-4-neon-high",
                "lastUserInput": "next task",
                "initialNumSteps": 20,
            },
            extra_env={"QUOTA_GUARD_AGY_FILE": str(quota_file)},
        )
        self.assertEqual(json.loads(cli_new_turn.stdout), {})

        # ...while switching to Claude (3p-5h bucket) STILL triggers guard independently!
        cli_3p = run_script(
            "agy_hook.py",
            {
                "hookEventName": "PreInvocation",
                "conversationId": "conv-cli-3p",
                "transcriptPath": str(cli_transcript),
                "modelName": "claude-opus-5-5-high",
                "lastUserInput": "review code",
                "initialNumSteps": 1,
            },
            extra_env={"QUOTA_GUARD_AGY_FILE": str(quota_file)},
        )
        out_3p = json.loads(cli_3p.stdout)
        self.assertEqual(len(out_3p.get("injectSteps", [])), 1)
        self.assertIn("3p-5h", out_3p["injectSteps"][0]["systemMessage"]["systemMessage"])

    def test_project_name_and_mobile_notify_dry_run(self) -> None:
        repo_dir = self.tmp_dir / "my-awesome-repo"
        sub_dir = repo_dir / "src" / "pkg"
        (repo_dir / ".git").mkdir(parents=True, exist_ok=True)
        sub_dir.mkdir(parents=True, exist_ok=True)

        future_reset = int(time.time()) + 2100
        res = run_script(
            "notify_mobile.py",
            args=[
                "--tool",
                "codex",
                "--session-id",
                "sess-notify",
                "--cwd",
                str(sub_dir),
                "--remaining",
                "8.5",
                "--used",
                "91.5",
                "--resets-at",
                str(future_reset),
                "--weekly-used",
                "55.0",
                "--dry-run",
            ],
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        out = json.loads(res.stdout)
        self.assertTrue(out.get("ok"))
        self.assertIn("[QuotaGuard]", out.get("subject", ""))
        self.assertIn("my-awesome-repo", out.get("subject", ""))
        self.assertIn("8.5%", out.get("subject", ""))
        self.assertIn("my-awesome-repo 프로젝트 진행 중", out.get("body", ""))
        self.assertTrue(str(out.get("req_id", "")).startswith("QG-"))

    def test_imap_reply_parsing_quote_stripping_and_security(self) -> None:
        sys.path.insert(0, str(BASE_DIR))
        import imap_reply_watcher as irw

        req_id = "QG-1234ABCD"

        # 1. Direct Gmail reply with quoted original email containing BOTH keywords
        quoted_reply_resume = (
            "나중에 리셋 후 재개해줘\n\n"
            "2026년 12월 1일 (화) 오후 3:45 작성:\n"
            "> [QuotaGuard 알림]\n"
            "> - 방법 B: '리셋 후 재개' 또는 '지금 계속'으로 답장\n"
        )
        self.assertEqual(
            irw.parse_reply_command(
                f"Re: [QuotaGuard][{req_id}] demo 진행 중 Codex 5시간 잔여 9.0%",
                quoted_reply_resume,
                req_id,
            ),
            "RESUME",
        )

        # 2. Direct Gmail reply for CONTINUE with English quote header
        quoted_reply_continue = (
            "지금 계속 진행해\n\n"
            "On Tue, Dec 1, 2026 at 3:45 PM user wrote:\n"
            "> '리셋 후 재개' 또는 '지금 계속'\n"
        )
        self.assertEqual(
            irw.parse_reply_command(
                f"Re: [QuotaGuard][{req_id}] demo",
                quoted_reply_continue,
                req_id,
            ),
            "CONTINUE",
        )

        # 3. ChatGPT Gmail connector reply using subject token
        self.assertEqual(
            irw.parse_reply_command(
                f"[QuotaGuard-Reply][{req_id}] RESUME",
                "",
                req_id,
            ),
            "RESUME",
        )

        # 4. Wrong or missing req_id must be rejected
        self.assertIsNone(
            irw.parse_reply_command(
                "Re: [QuotaGuard][QG-WRONG999] demo",
                "지금 계속",
                req_id,
            )
        )

        # 5. Execute remote RESUME and CONTINUE in dry-run mode
        future_reset = int(time.time()) + 2400
        res_resume = irw.execute_remote_command(
            command="RESUME",
            session_id="sess-remote-1",
            resets_at=future_reset,
            cwd=str(self.tmp_dir),
            project_name="demo-proj",
            req_id=req_id,
            dry_run=True,
        )
        self.assertEqual(res_resume["command"], "RESUME")
        self.assertTrue(res_resume["result"]["ok"])

        res_cont = irw.execute_remote_command(
            command="CONTINUE",
            session_id="sess-remote-1",
            resets_at=future_reset,
            cwd=str(self.tmp_dir),
            project_name="demo-proj",
            req_id=req_id,
            dry_run=True,
        )
        self.assertEqual(res_cont["command"], "CONTINUE")
        self.assertTrue(res_cont["override"]["approved"])

        # 6. Antigravity remote RESUME and per-bucket CONTINUE
        agy_rk = "gemini-5h:2026-12-01T11:03:44Z"
        agy_res = irw.execute_remote_command(
            command="RESUME",
            session_id="conv-remote-agy-1",
            resets_at=future_reset,
            cwd=str(self.tmp_dir),
            project_name="agy-proj",
            req_id="QG-AGY11111",
            tool="antigravity",
            reset_key=agy_rk,
            dry_run=True,
        )
        self.assertEqual(agy_res["tool"], "antigravity")
        self.assertTrue(agy_res["result"]["ok"])
        self.assertIn("QuotaGuard_Agy_", agy_res["result"]["task_name"])

        agy_cont = irw.execute_remote_command(
            command="CONTINUE",
            session_id="conv-remote-agy-1",
            resets_at=future_reset,
            cwd=str(self.tmp_dir),
            project_name="agy-proj",
            req_id="QG-AGY11111",
            tool="antigravity",
            reset_key=agy_rk,
            dry_run=True,
        )
        self.assertEqual(agy_cont["tool"], "antigravity")
        self.assertTrue(agy_cont["override"]["approved"])
        self.assertEqual(agy_cont["override"]["reset_key"], agy_rk)

        # Verify Antigravity mobile notification payload dry-run
        agy_mail = run_script(
            "notify_mobile.py",
            args=[
                "--tool",
                "antigravity",
                "--session-id",
                "conv-remote-agy-1",
                "--cwd",
                str(self.tmp_dir),
                "--project",
                "agy-proj",
                "--remaining",
                "7.5",
                "--used",
                "92.5",
                "--resets-at",
                str(future_reset),
                "--reset-key",
                agy_rk,
                "--dry-run",
            ],
        )
        agy_mail_out = json.loads(agy_mail.stdout)
        self.assertTrue(agy_mail_out.get("ok"))
        self.assertIn("Antigravity 5시간 사용량 잔여 7.5%", agy_mail_out.get("subject", ""))

    def test_claude_statusline_hooks_and_remote_flow(self) -> None:
        claude_quota_file = self.tmp_dir / "claude-quota.json"
        future_reset = int(time.time()) + 2400

        # 1. Statusline parses official Claude Code rate_limits and writes cache
        sl_payload = {
            "session_id": "claude-sess-1",
            "cwd": str(self.tmp_dir),
            "model": {"id": "claude-sonnet-4-6", "display_name": "Sonnet 4.6"},
            "rate_limits": {
                "five_hour": {"used_percentage": 92.0, "resets_at": future_reset},
                "seven_day": {"used_percentage": 41.0, "resets_at": future_reset + 500000},
            },
        }
        sl_res = run_script(
            "claude_statusline.py",
            sl_payload,
            extra_env={"QUOTA_GUARD_CLAUDE_FILE": str(claude_quota_file)},
        )
        self.assertEqual(sl_res.returncode, 0, sl_res.stderr)
        # Write directly to test isolated path for hook reads
        claude_quota_file.write_text(
            json.dumps(
                {
                    "updated_at": time.time(),
                    "session_id": "claude-sess-1",
                    "rate_limits": sl_payload["rate_limits"],
                }
            ),
            encoding="utf-8",
        )

        # 2. PostToolUse halts turn (continue: false) when remaining 8% <= 10%
        p_res = run_script(
            "claude_hook.py",
            {
                "hook_event_name": "PostToolUse",
                "session_id": "claude-sess-1",
                "cwd": str(self.tmp_dir),
            },
            extra_env={"QUOTA_GUARD_CLAUDE_FILE": str(claude_quota_file)},
        )
        p_out = json.loads(p_res.stdout)
        self.assertIs(p_out.get("continue"), False)
        self.assertIn("Claude Code", p_out.get("systemMessage", ""))
        self.assertIn("8.0%", p_out.get("systemMessage", ""))

        # 3. UserPromptSubmit "리셋 후 재개" schedules and blocks cleanly
        s_res = run_script(
            "claude_hook.py",
            {
                "hook_event_name": "UserPromptSubmit",
                "session_id": "claude-sess-1",
                "cwd": str(self.tmp_dir),
                "prompt": "리셋 후 재개해줘",
            },
            extra_env={"QUOTA_GUARD_CLAUDE_FILE": str(claude_quota_file)},
        )
        s_out = json.loads(s_res.stdout)
        self.assertEqual(s_out.get("decision"), "block")
        self.assertIn("예약되었습니다", s_out.get("reason", ""))

        # 4. UserPromptSubmit "지금 계속" approves current window -> PostToolUse passes
        a_res = run_script(
            "claude_hook.py",
            {
                "hook_event_name": "UserPromptSubmit",
                "session_id": "claude-sess-1",
                "cwd": str(self.tmp_dir),
                "prompt": "지금 계속 진행해",
            },
            extra_env={"QUOTA_GUARD_CLAUDE_FILE": str(claude_quota_file)},
        )
        self.assertIn("해제", json.loads(a_res.stdout).get("systemMessage", ""))

        pass_res = run_script(
            "claude_hook.py",
            {
                "hook_event_name": "PostToolUse",
                "session_id": "claude-sess-1",
                "cwd": str(self.tmp_dir),
            },
            extra_env={"QUOTA_GUARD_CLAUDE_FILE": str(claude_quota_file)},
        )
        self.assertEqual(json.loads(pass_res.stdout), {})

        # 5. Remote IMAP command for Claude Code (dry-run)
        sys.path.insert(0, str(BASE_DIR))
        import imap_reply_watcher as irw

        rem_res = irw.execute_remote_command(
            command="RESUME",
            session_id="claude-sess-1",
            resets_at=future_reset,
            cwd=str(self.tmp_dir),
            project_name="claude-proj",
            req_id="QG-CLD11111",
            tool="claude",
            dry_run=True,
        )
        self.assertEqual(rem_res["tool"], "claude")
        self.assertIn("QuotaGuard_Claude_", rem_res["result"]["task_name"])

    def test_installer_and_uninstaller_preserve_existing_configs(self) -> None:
        fake_home = self.tmp_dir / "fake_home"
        (fake_home / ".claude").mkdir(parents=True, exist_ok=True)
        (fake_home / ".gemini" / "config").mkdir(parents=True, exist_ok=True)
        # Seed pre-existing user config
        (fake_home / ".claude" / "settings.json").write_text(
            json.dumps({"theme": "dark", "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "echo keep"}]}]}}),
            encoding="utf-8",
        )
        (fake_home / ".gemini" / "config" / "hooks.json").write_text(
            json.dumps({"my-existing-hook": {"enabled": True}}),
            encoding="utf-8",
        )

        # Install all 3 tools into fake_home
        inst = run_script("install.py", args=["--tools", "all", "--home", str(fake_home)])
        self.assertEqual(inst.returncode, 0, inst.stdout + inst.stderr)

        claude_cfg = json.loads((fake_home / ".claude" / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual(claude_cfg.get("theme"), "dark")
        self.assertIn("Stop", claude_cfg.get("hooks", {}))
        self.assertIn("claude_statusline.py", claude_cfg["statusLine"]["command"])
        self.assertIn("PostToolUse", claude_cfg["hooks"])

        gem_cfg = json.loads((fake_home / ".gemini" / "config" / "hooks.json").read_text(encoding="utf-8"))
        self.assertIn("my-existing-hook", gem_cfg)
        self.assertIn("quota-guard", gem_cfg)
        self.assertTrue((fake_home / ".codex" / "hooks.json").exists())

        # Uninstall all -> QuotaGuard removed, pre-existing settings preserved
        uninst = run_script("install.py", args=["--uninstall", "--tools", "all", "--home", str(fake_home)])
        self.assertEqual(uninst.returncode, 0, uninst.stdout + uninst.stderr)

        claude_after = json.loads((fake_home / ".claude" / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual(claude_after.get("theme"), "dark")
        self.assertIn("Stop", claude_after.get("hooks", {}))
        self.assertNotIn("statusLine", claude_after)
        self.assertNotIn("PostToolUse", claude_after.get("hooks", {}))

        gem_after = json.loads((fake_home / ".gemini" / "config" / "hooks.json").read_text(encoding="utf-8"))
        self.assertIn("my-existing-hook", gem_after)
        self.assertNotIn("quota-guard", gem_after)


if __name__ == "__main__":
    unittest.main(verbosity=2)
