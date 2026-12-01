#!/usr/bin/env python3
"""Hidden, zero-token official Antigravity quota refresher for Desktop App users.

Briefly launches the unmodified `agy.exe` CLI with WindowStyle Hidden (0 prompts,
0 model calls, 0 quota consumed) until its official `statusLine` writes fresh
`gemini-5h` / `3p-5h` quota data to `state/agy-quota.json`, then terminates
`agy.exe` immediately and cleans up its transient launcher task.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from pathlib import Path

from guard_core import (
    AGY_QUOTA_PATH,
    BASE_DIR,
    NO_WINDOW,
    cleanup_scheduled_task,
    find_agy_exe,
    load_state,
    log_event,
    save_state,
)


def _ps_quote(value: str) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def refresh_quota_once(timeout_seconds: int = 16) -> bool:
    agy_exe = find_agy_exe()
    if not agy_exe:
        log_event("agy_refresh.log", "agy.exe not found; skipping refresh.")
        return False

    st = load_state()
    ref = st.setdefault("agy_refresh", {})
    now = time.time()
    if ref.get("running") and (now - float(ref.get("started_at", 0))) < 25:
        return False
    ref["running"] = True
    ref["started_at"] = now
    save_state(st)

    ps_script = f"""
$ErrorActionPreference = 'Continue'
$agy = {_ps_quote(agy_exe)}
$workDir = {_ps_quote(str(BASE_DIR))}
$quotaFile = {_ps_quote(str(AGY_QUOTA_PATH))}
$beforeMtime = if (Test-Path $quotaFile) {{ (Get-Item $quotaFile).LastWriteTimeUtc }} else {{ [datetime]::MinValue }}
$p = $null
$ok = $false
try {{
    $p = Start-Process -FilePath $agy -WorkingDirectory $workDir -WindowStyle Hidden -PassThru
    $steps = [int]({int(timeout_seconds)} * 2.5)
    for ($i = 0; $i -lt $steps; $i++) {{
        Start-Sleep -Milliseconds 400
        if (Test-Path $quotaFile) {{
            $curMtime = (Get-Item $quotaFile).LastWriteTimeUtc
            if ($curMtime -gt $beforeMtime) {{
                $txt = Get-Content $quotaFile -Raw -ErrorAction SilentlyContinue
                if ($txt -and $txt -match '"remaining_fraction"') {{
                    $ok = $true
                    break
                }}
            }}
        }}
        if ($p.HasExited) {{ break }}
    }}
}} finally {{
    if ($p -and -not $p.HasExited) {{
        Stop-Process -Id $p.Id -Force -ErrorAction SilentlyContinue
    }}
}}
if ($ok) {{ Write-Output 'REFRESH_OK' }} else {{ Write-Output 'REFRESH_TIMEOUT' }}
"""
    try:
        proc = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-WindowStyle",
                "Hidden",
                "-Command",
                ps_script,
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=NO_WINDOW,
            timeout=timeout_seconds + 10,
        )
        ok = "REFRESH_OK" in (proc.stdout or "")
        log_event(
            "agy_refresh.log",
            f"Hidden agy quota refresh ok={ok} rc={proc.returncode}",
        )
        return ok
    except Exception as exc:
        log_event("agy_refresh.log", f"Refresh exception: {exc}")
        return False
    finally:
        st2 = load_state()
        ref2 = st2.setdefault("agy_refresh", {})
        ref2["running"] = False
        ref2["finished_at"] = time.time()
        save_state(st2)


def main() -> int:
    parser = argparse.ArgumentParser(description="Hidden Antigravity quota refresher")
    parser.add_argument("--timeout", type=int, default=16)
    parser.add_argument("--self-task-name", default="")
    args = parser.parse_args()
    try:
        ok = refresh_quota_once(timeout_seconds=args.timeout)
        return 0 if ok else 1
    finally:
        if args.self_task_name:
            cleanup_scheduled_task(args.self_task_name)


if __name__ == "__main__":
    raise SystemExit(main())
