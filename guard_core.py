#!/usr/bin/env python3
"""Shared core for Codex and Antigravity 5-hour quota guard."""

from __future__ import annotations

import argparse
import glob
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

BASE_DIR = Path(__file__).resolve().parent
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if sys.platform == "win32" else 0
CONFIG_PATH = BASE_DIR / "config.json"
STATE_DIR = BASE_DIR / "state"
STATE_PATH = STATE_DIR / "state.json"
AGY_QUOTA_PATH = STATE_DIR / "agy-quota.json"
CLAUDE_QUOTA_PATH = STATE_DIR / "claude-quota.json"
LOGS_DIR = STATE_DIR / "logs"

DEFAULT_CONFIG: Dict[str, Any] = {
    "enabled": True,
    "remaining_threshold_percent": 10.0,
    "resume_buffer_seconds": 60,
    "dialog_cooldown_seconds": 30,
    "agy_quota_max_age_seconds": 900,
    "claude_quota_max_age_seconds": 900,
    "codex": {
        "enabled": True,
        "resume_prompt": "5시간 사용량 한도가 리셋되었습니다. 직전에 중단한 작업을 이어서 진행하세요.",
        "continue_prompt": "사용자 승인 완료: 5시간 한도 경고 이후에도 직전에 중단한 작업을 계속 진행하세요.",
    },
    "antigravity": {
        "enabled": True,
        "resume_prompt": "5시간 사용량 한도가 리셋되었습니다. 직전에 중단한 작업을 이어서 진행하세요.",
        "continue_prompt": "사용자 승인 완료: 5시간 한도 경고 이후에도 직전에 중단한 작업을 계속 진행하세요.",
        "resume_extra_args": [],
    },
    "claude": {
        "enabled": True,
        "resume_prompt": "5시간 사용량 한도가 리셋되었습니다. 직전에 중단한 작업을 이어서 진행하세요.",
        "continue_prompt": "사용자 승인 완료: 5시간 한도 경고 이후에도 직전에 중단한 작업을 계속 진행하세요.",
        "resume_extra_args": [],
    },
    "notifications": {
        "chatgpt_gmail_trigger": {
            "enabled": False,
            "gmail_address": "",
            "recipient_address": "",
            "subject_tag": "[QuotaGuard]",
            "notify_codex": True,
            "notify_antigravity": True,
            "notify_claude": True,
            "enable_imap_reply": True,
            "imap_poll_interval_seconds": 15,
        }
    },
}


def ensure_dirs() -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    LOGS_DIR.mkdir(parents=True, exist_ok=True)


def log_event(log_name: str, message: str) -> None:
    try:
        ensure_dirs()
        ts = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S")
        with open(LOGS_DIR / log_name, "a", encoding="utf-8") as f:
            f.write(f"[{ts}] {message}\n")
    except Exception:
        pass


def atomic_write_json(path: Path, data: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    for attempt in range(5):
        tmp_path: Optional[Path] = None
        try:
            fd, tmp_name = tempfile.mkstemp(
                prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent)
            )
            tmp_path = Path(tmp_name)
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            os.replace(str(tmp_path), str(path))
            return
        except OSError:
            if tmp_path and tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass
            time.sleep(0.05 * (attempt + 1))


def read_json(path: Path, default: Dict[str, Any]) -> Dict[str, Any]:
    if not path.exists():
        return json.loads(json.dumps(default))
    for attempt in range(4):
        try:
            with open(path, "r", encoding="utf-8-sig") as f:
                data = json.load(f)
            if isinstance(data, dict):
                return data
            return json.loads(json.dumps(default))
        except (OSError, json.JSONDecodeError):
            time.sleep(0.03 * (attempt + 1))
    return json.loads(json.dumps(default))


def load_config() -> Dict[str, Any]:
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    raw = read_json(CONFIG_PATH, {})
    for k, v in raw.items():
        if isinstance(v, dict) and isinstance(cfg.get(k), dict):
            cfg[k].update(v)
        else:
            cfg[k] = v
    return cfg


def default_state() -> Dict[str, Any]:
    return {
        "overrides": {},
        "dialogs": {},
        "pending_approvals": {},
        "scheduled_resumes": {},
        "sent_notifications": {},
        "active_watchers": {},
        "agy_refresh": {},
    }


def get_project_name(cwd: Optional[str]) -> str:
    """Resolve human-friendly project name (Git root folder name preferred)."""
    if not cwd or not str(cwd).strip():
        return "현재 작업"
    try:
        p = Path(str(cwd)).resolve()
        if p.is_file():
            p = p.parent
        cur = p
        for _ in range(10):
            if (cur / ".git").exists():
                return cur.name or str(cur)
            if cur.parent == cur:
                break
            cur = cur.parent
        return p.name or str(p)
    except OSError:
        return Path(str(cwd)).name or "현재 작업"


def load_state() -> Dict[str, Any]:
    st = default_state()
    raw = read_json(STATE_PATH, {})
    for k in st:
        if isinstance(raw.get(k), dict):
            st[k] = raw[k]
    return st


def save_state(state: Dict[str, Any]) -> None:
    ensure_dirs()
    atomic_write_json(STATE_PATH, state)


def format_local_time(epoch: float) -> str:
    return datetime.fromtimestamp(epoch).astimezone().strftime("%Y-%m-%d %H:%M:%S")


def format_local_hm(epoch: float) -> str:
    return datetime.fromtimestamp(epoch).astimezone().strftime("%H:%M:%S")


def format_duration(seconds: float) -> str:
    sec = max(0, int(round(seconds)))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    if h > 0:
        return f"{h}시간 {m}분"
    if m > 0:
        return f"{m}분 {s}초"
    return f"{s}초"


def normalize_reset_bucket(epoch: int) -> str:
    """Round Unix epoch to nearest 5-minute bucket to absorb backend +/-1s jitter."""
    return str(int(round(int(epoch) / 300.0)) * 300)


def parse_iso_to_epoch(iso_str: Optional[str]) -> Optional[float]:
    if not iso_str or not isinstance(iso_str, str):
        return None
    try:
        s = iso_str.strip()
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        return datetime.fromisoformat(s).timestamp()
    except ValueError:
        return None


def is_approved(tool: str, reset_key: str) -> bool:
    if not reset_key:
        return False
    st = load_state()
    entry = st.get("overrides", {}).get(tool)
    if not isinstance(entry, dict):
        return False
    norm_key = (
        normalize_reset_bucket(int(reset_key))
        if (tool != "antigravity" and str(reset_key).isdigit() and int(reset_key) > 86400)
        else str(reset_key)
    )
    # Support both single-window dict and nested per-bucket dict
    if "reset_key" in entry:
        stored = str(entry.get("reset_key", ""))
        if tool != "antigravity" and stored.isdigit() and int(stored) > 86400:
            stored = normalize_reset_bucket(int(stored))
        return stored == norm_key and bool(entry.get("approved", False))
    sub = entry.get(norm_key)
    return isinstance(sub, dict) and bool(sub.get("approved", False))


def approve_window(tool: str, reset_key: str, note: str = "") -> Dict[str, Any]:
    st = load_state()
    record = {
        "reset_key": str(reset_key),
        "approved": True,
        "approved_at": time.time(),
        "note": note,
    }
    if tool == "antigravity" and ":" in str(reset_key):
        bucket_map = st.setdefault("overrides", {}).get(tool)
        if not isinstance(bucket_map, dict) or "reset_key" in bucket_map:
            bucket_map = {}
        bucket_prefix = str(reset_key).split(":", 1)[0] + ":"
        # Replace older approvals for the same bucket only
        for k in list(bucket_map.keys()):
            if k.startswith(bucket_prefix):
                bucket_map.pop(k, None)
        bucket_map[str(reset_key)] = record
        st["overrides"][tool] = bucket_map
    else:
        # Normalize raw epoch strings (e.g. from approval_dialog.ps1) into 5-min bucket
        if str(reset_key).isdigit() and int(reset_key) > 86400:
            record["reset_key"] = normalize_reset_bucket(int(reset_key))
        st.setdefault("overrides", {})[tool] = record
    # Clear pending approvals for this tool/window
    pending = st.get("pending_approvals", {})
    for cid in list(pending.keys()):
        item = pending.get(cid)
        if (
            isinstance(item, dict)
            and item.get("tool") == tool
            and str(item.get("reset_key", "")) == str(reset_key)
        ):
            pending.pop(cid, None)
    save_state(st)
    log_event("guard.log", f"Approved tool={tool} reset_key={reset_key} note={note}")
    return record


def clear_overrides(tool: Optional[str] = None) -> None:
    st = load_state()
    if tool:
        st.get("overrides", {}).pop(tool, None)
        st.get("dialogs", {}).pop(tool, None)
        for cid in list(st.get("pending_approvals", {}).keys()):
            if st["pending_approvals"][cid].get("tool") == tool:
                st["pending_approvals"].pop(cid, None)
    else:
        st["overrides"] = {}
        st["dialogs"] = {}
        st["pending_approvals"] = {}
    save_state(st)


def can_spawn_dialog(tool: str, session_id: str, reset_key: str, cooldown: float) -> bool:
    st = load_state()
    key = f"{tool}:{session_id}"
    entry = st.get("dialogs", {}).get(key)
    if not isinstance(entry, dict):
        return True
    now = time.time()
    if entry.get("open") and (now - float(entry.get("spawned_at", 0))) < 3600:
        return False
    if (
        str(entry.get("reset_key", "")) == str(reset_key)
        and (now - float(entry.get("spawned_at", 0))) < cooldown
    ):
        return False
    return True


def mark_dialog_state(
    tool: str, session_id: str, reset_key: str, is_open: bool
) -> None:
    st = load_state()
    key = f"{tool}:{session_id}"
    if is_open:
        st.setdefault("dialogs", {})[key] = {
            "open": True,
            "reset_key": str(reset_key),
            "spawned_at": time.time(),
        }
    else:
        entry = st.setdefault("dialogs", {}).get(key, {})
        entry["open"] = False
        entry["closed_at"] = time.time()
        st["dialogs"][key] = entry
    save_state(st)


# ---------------------------------------------------------------------------
# Codex 5-hour rate-limit parsing
# ---------------------------------------------------------------------------

def _extract_last_codex_rate_limit_from_file(path: Path) -> Optional[Dict[str, Any]]:
    """Fast tail-first scan of a Codex rollout JSONL file for rate_limits."""
    if not path.exists() or not path.is_file():
        return None
    try:
        size = path.stat().st_size
        if size == 0:
            return None
        # Read tail chunks progressively so huge transcripts stay fast
        chunk_sizes = [262144, 2097152, size]
        seen_full = False
        for chunk in chunk_sizes:
            if seen_full:
                break
            read_size = min(size, chunk)
            if read_size == size:
                seen_full = True
            with open(path, "rb") as f:
                if read_size < size:
                    f.seek(size - read_size)
                    f.readline()  # discard partial line
                data = f.read().decode("utf-8", errors="ignore")
            lines = data.splitlines()
            for line in reversed(lines):
                if '"rate_limits"' not in line:
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                payload = obj.get("payload")
                if not isinstance(payload, dict):
                    continue
                rl = payload.get("rate_limits")
                if not isinstance(rl, dict):
                    continue
                primary = rl.get("primary")
                if not isinstance(primary, dict):
                    continue
                if "used_percent" in primary and primary.get("resets_at") is not None:
                    return {
                        "source_file": str(path),
                        "event_timestamp": obj.get("timestamp"),
                        "file_mtime": path.stat().st_mtime,
                        "rate_limits": rl,
                    }
    except OSError:
        return None
    return None


def _parse_codex_record(rec: Dict[str, Any], now: Optional[float] = None) -> Optional[Dict[str, Any]]:
    now_ts = time.time() if now is None else now
    rl = rec.get("rate_limits", {})
    primary = rl.get("primary")
    secondary = rl.get("secondary")
    if not isinstance(primary, dict):
        return None
    try:
        used_pct = float(primary["used_percent"])
        resets_at = int(primary["resets_at"])
        window_minutes = int(primary.get("window_minutes", 300))
    except (KeyError, TypeError, ValueError):
        return None

    remaining_pct = max(0.0, min(100.0, 100.0 - used_pct))
    seconds_until_reset = max(0, int(resets_at - now_ts))
    is_active = resets_at > now_ts

    weekly_used = None
    weekly_resets_at = None
    if isinstance(secondary, dict) and secondary.get("used_percent") is not None:
        try:
            weekly_used = float(secondary["used_percent"])
            if secondary.get("resets_at") is not None:
                weekly_resets_at = int(secondary["resets_at"])
        except (TypeError, ValueError):
            pass

    return {
        "tool": "codex",
        "source_file": rec.get("source_file"),
        "event_timestamp": rec.get("event_timestamp"),
        "window_minutes": window_minutes,
        "used_percent": round(used_pct, 2),
        "remaining_percent": round(remaining_pct, 2),
        "resets_at": resets_at,
        "reset_key": normalize_reset_bucket(resets_at),
        "reset_time_local": format_local_time(resets_at),
        "seconds_until_reset": seconds_until_reset,
        "is_active": is_active,
        "weekly_used_percent": round(weekly_used, 2) if weekly_used is not None else None,
        "weekly_resets_at": weekly_resets_at,
        "plan_type": rl.get("plan_type"),
    }


def read_codex_rate_limit(
    transcript_path: Optional[str] = None, now: Optional[float] = None
) -> Optional[Dict[str, Any]]:
    """Read latest Codex 5h rate limit from current transcript or recent sessions."""
    # Allow explicit override file for deterministic testing
    override_file = os.environ.get("QUOTA_GUARD_CODEX_FILE")
    if override_file:
        rec = _extract_last_codex_rate_limit_from_file(Path(override_file))
        return _parse_codex_record(rec, now=now) if rec else None

    candidates: List[Dict[str, Any]] = []
    if transcript_path:
        p = Path(transcript_path)
        rec = _extract_last_codex_rate_limit_from_file(p)
        if rec:
            candidates.append(rec)

    codex_home = Path(os.environ.get("CODEX_HOME", str(Path.home() / ".codex")))
    sessions_dir = codex_home / "sessions"
    if sessions_dir.exists():
        try:
            files = sorted(
                sessions_dir.rglob("rollout-*.jsonl"),
                key=lambda x: x.stat().st_mtime,
                reverse=True,
            )[:5]
            for f in files:
                if transcript_path and Path(transcript_path).resolve() == f.resolve():
                    continue
                rec = _extract_last_codex_rate_limit_from_file(f)
                if rec:
                    candidates.append(rec)
        except OSError:
            pass

    if not candidates:
        return None

    def sort_key(item: Dict[str, Any]) -> Tuple[float, float]:
        ts = parse_iso_to_epoch(item.get("event_timestamp")) or 0.0
        return (ts, float(item.get("file_mtime", 0.0)))

    best = max(candidates, key=sort_key)
    return _parse_codex_record(best, now=now)


# ---------------------------------------------------------------------------
# Antigravity CLI statusLine quota parsing
# ---------------------------------------------------------------------------

def _model_family(model_name: Optional[str]) -> str:
    if not model_name:
        return "gemini"
    m = model_name.lower()
    if any(k in m for k in ("claude", "anthropic", "gpt", "openai", "sonnet", "opus")):
        return "partner"
    return "gemini"


def _bucket_matches_family(bucket_id: str, family: str) -> bool:
    b = bucket_id.lower()
    is_partner_bucket = (
        b.startswith("3p-")
        or b == "3p"
        or any(k in b for k in ("3p", "claude", "gpt", "partner", "third", "anthropic", "openai"))
    )
    if family == "partner":
        return is_partner_bucket
    return ("gemini" in b) or (not is_partner_bucket)


def _is_weekly_bucket(bucket_id: str, reset_in_seconds: Optional[float]) -> bool:
    b = bucket_id.lower()
    if any(k in b for k in ("week", "7d", "weekly")):
        return True
    if any(k in b for k in ("5h", "five", "short", "rolling", "hourly", "session")):
        return False
    # 5-hour window is <= 18000s (allow small clock skew up to 21600s = 6h)
    if reset_in_seconds is not None and reset_in_seconds > 21600:
        return True
    return False


def read_agy_quota(
    model_name: Optional[str] = None,
    max_age_seconds: Optional[float] = None,
    now: Optional[float] = None,
) -> Optional[Dict[str, Any]]:
    """Read latest Antigravity CLI statusLine cached quota."""
    now_ts = time.time() if now is None else now
    quota_path = Path(os.environ.get("QUOTA_GUARD_AGY_FILE", str(AGY_QUOTA_PATH)))
    raw = read_json(quota_path, {})
    if not raw or not isinstance(raw.get("quota"), dict) or not raw["quota"]:
        return None

    updated_at = float(raw.get("updated_at", 0.0))
    age = max(0.0, now_ts - updated_at)
    if max_age_seconds is not None and age > max_age_seconds:
        return None

    active_model = model_name or (
        raw.get("model", {}).get("id") if isinstance(raw.get("model"), dict) else None
    )
    family = _model_family(active_model)

    five_hour_candidates: List[Dict[str, Any]] = []
    weekly_candidates: List[Dict[str, Any]] = []

    for bucket_id, info in raw["quota"].items():
        if not isinstance(info, dict):
            continue
        if info.get("disabled"):
            continue
        frac = info.get("remaining_fraction")
        if frac is None:
            continue
        try:
            remaining_pct = max(0.0, min(100.0, float(frac) * 100.0))
        except (TypeError, ValueError):
            continue

        reset_iso = info.get("reset_time")
        reset_epoch = parse_iso_to_epoch(reset_iso)
        reset_in = info.get("reset_in_seconds")
        if reset_epoch is None and reset_in is not None:
            try:
                reset_epoch = updated_at + float(reset_in)
            except (TypeError, ValueError):
                reset_epoch = None

        live_reset_in: Optional[float] = None
        if reset_epoch is not None:
            live_reset_in = reset_epoch - now_ts
        elif reset_in is not None:
            try:
                live_reset_in = float(reset_in) - age
            except (TypeError, ValueError):
                live_reset_in = None

        entry = {
            "bucket_id": bucket_id,
            "matches_family": _bucket_matches_family(bucket_id, family),
            "remaining_percent": round(remaining_pct, 2),
            "used_percent": round(max(0.0, 100.0 - remaining_pct), 2),
            "reset_time": reset_iso,
            "resets_at": int(reset_epoch) if reset_epoch is not None else None,
            "seconds_until_reset": max(0, int(live_reset_in)) if live_reset_in is not None else None,
            "is_active": (live_reset_in is None) or (live_reset_in > 0),
        }

        if _is_weekly_bucket(bucket_id, float(reset_in) if reset_in is not None else live_reset_in):
            weekly_candidates.append(entry)
        else:
            five_hour_candidates.append(entry)

    # Prefer matching family, then lowest remaining %
    def pick_best(items: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        if not items:
            return None
        family_items = [x for x in items if x["matches_family"]]
        pool = family_items or items
        return min(pool, key=lambda x: x["remaining_percent"])

    five_h = pick_best(five_hour_candidates)
    weekly = pick_best(weekly_candidates)

    if five_h is None:
        return {
            "tool": "antigravity",
            "has_five_hour_bucket": False,
            "updated_at": updated_at,
            "age_seconds": round(age, 1),
            "model": active_model,
            "all_buckets": list(raw["quota"].keys()),
            "weekly": weekly,
        }

    reset_part = (
        normalize_reset_bucket(int(five_h["resets_at"]))
        if five_h.get("resets_at") is not None and int(five_h["resets_at"]) > 86400
        else (
            str(five_h["reset_time"])
            if five_h.get("reset_time")
            else str(five_h.get("resets_at", "unknown"))
        )
    )
    reset_key = f"{five_h['bucket_id']}:{reset_part}"
    resets_at = five_h.get("resets_at")
    is_epoch_zero = resets_at is not None and int(resets_at) <= 86400
    reset_local_str = (
        "미사용(100%)"
        if is_epoch_zero
        else (format_local_time(resets_at) if resets_at else str(five_h["reset_time"]))
    )
    return {
        "tool": "antigravity",
        "has_five_hour_bucket": True,
        "updated_at": updated_at,
        "age_seconds": round(age, 1),
        "model": active_model,
        "bucket_id": five_h["bucket_id"],
        "remaining_percent": five_h["remaining_percent"],
        "used_percent": five_h["used_percent"],
        "reset_time": five_h["reset_time"],
        "resets_at": None if is_epoch_zero else resets_at,
        "reset_key": reset_key,
        "reset_time_local": reset_local_str,
        "seconds_until_reset": None if is_epoch_zero else five_h["seconds_until_reset"],
        "is_active": (not is_epoch_zero) and five_h["is_active"],
        "weekly_remaining_percent": weekly["remaining_percent"] if weekly else None,
        "weekly_used_percent": weekly["used_percent"] if weekly else None,
        "weekly_bucket_id": weekly["bucket_id"] if weekly else None,
        "all_buckets": list(raw["quota"].keys()),
    }


# ---------------------------------------------------------------------------
# Codex binary discovery & Windows Scheduled Task registration
# ---------------------------------------------------------------------------

def find_codex_exe() -> Optional[str]:
    local_app = os.environ.get("LOCALAPPDATA", "")
    candidates: List[Path] = []
    if local_app:
        pattern = os.path.join(local_app, "OpenAI", "Codex", "bin", "*", "codex.exe")
        for hit in glob.glob(pattern):
            p = Path(hit)
            if p.is_file():
                candidates.append(p)
        direct = Path(local_app) / "OpenAI" / "Codex" / "bin" / "codex.exe"
        if direct.is_file():
            candidates.append(direct)
    if candidates:
        candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        return str(candidates[0])
    which = shutil.which("codex")
    return which


def find_agy_exe() -> Optional[str]:
    local_app = os.environ.get("LOCALAPPDATA", "")
    if local_app:
        p = Path(local_app) / "agy" / "bin" / "agy.exe"
        if p.is_file():
            return str(p)
    return shutil.which("agy")


def find_claude_exe() -> Optional[str]:
    which = shutil.which("claude")
    if which:
        return which
    candidates = [
        Path.home() / ".local" / "bin" / "claude.exe",
        Path.home() / ".local" / "bin" / "claude",
    ]
    appdata = os.environ.get("APPDATA", "")
    if appdata:
        candidates.append(Path(appdata) / "npm" / "claude.cmd")
    for p in candidates:
        if p.is_file():
            return str(p)
    return None


def read_claude_quota(
    max_age_seconds: Optional[float] = None,
    now: Optional[float] = None,
) -> Optional[Dict[str, Any]]:
    """Read latest Claude Code statusLine cached `rate_limits`."""
    now_ts = time.time() if now is None else now
    quota_path = Path(os.environ.get("QUOTA_GUARD_CLAUDE_FILE", str(CLAUDE_QUOTA_PATH)))
    raw = read_json(quota_path, {})
    if not raw or not isinstance(raw.get("rate_limits"), dict):
        return None

    updated_at = float(raw.get("updated_at", 0.0))
    age = max(0.0, now_ts - updated_at)
    if max_age_seconds is not None and age > max_age_seconds:
        return None

    rl = raw["rate_limits"]
    five = rl.get("five_hour")
    if not isinstance(five, dict):
        return None

    used_pct: Optional[float] = None
    if five.get("used_percentage") is not None:
        try:
            used_pct = float(five["used_percentage"])
        except (TypeError, ValueError):
            used_pct = None
    elif five.get("remaining_percentage") is not None:
        try:
            used_pct = 100.0 - float(five["remaining_percentage"])
        except (TypeError, ValueError):
            used_pct = None
    if used_pct is None:
        return None

    resets_raw = five.get("resets_at")
    resets_at: Optional[int] = None
    if isinstance(resets_raw, (int, float)):
        resets_at = int(resets_raw)
    elif isinstance(resets_raw, str):
        parsed = parse_iso_to_epoch(resets_raw)
        if parsed is not None:
            resets_at = int(parsed)
        elif resets_raw.isdigit():
            resets_at = int(resets_raw)

    if resets_at is None:
        return None

    remaining_pct = max(0.0, min(100.0, 100.0 - used_pct))
    is_active = resets_at > now_ts
    seconds_until_reset = max(0, int(resets_at - now_ts))

    seven = rl.get("seven_day")
    weekly_used = None
    weekly_resets_at = None
    if isinstance(seven, dict) and seven.get("used_percentage") is not None:
        try:
            weekly_used = float(seven["used_percentage"])
            if seven.get("resets_at") is not None:
                weekly_resets_at = int(seven["resets_at"])
        except (TypeError, ValueError):
            pass

    return {
        "tool": "claude",
        "updated_at": updated_at,
        "age_seconds": round(age, 1),
        "session_id": raw.get("session_id", ""),
        "used_percent": round(used_pct, 2),
        "remaining_percent": round(remaining_pct, 2),
        "resets_at": resets_at,
        "reset_key": normalize_reset_bucket(resets_at),
        "reset_time_local": format_local_time(resets_at),
        "seconds_until_reset": seconds_until_reset,
        "is_active": is_active,
        "weekly_used_percent": round(weekly_used, 2) if weekly_used is not None else None,
        "weekly_resets_at": weekly_resets_at,
    }


def _ps_quote(value: str) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def schedule_codex_resume(
    session_id: str,
    resets_at: int,
    cwd: str = "",
    buffer_seconds: Optional[int] = None,
    dry_run: bool = False,
) -> Dict[str, Any]:
    cfg = load_config()
    buf = int(cfg.get("resume_buffer_seconds", 60) if buffer_seconds is None else buffer_seconds)
    now = int(time.time())
    run_epoch = max(now + 15, int(resets_at) + buf)
    run_dt = datetime.fromtimestamp(run_epoch).astimezone()
    short_id = "".join(c for c in session_id if c.isalnum())[:12] or "session"
    task_name = f"QuotaGuard_Codex_{short_id}"

    python_exe = sys.executable
    resume_script = str(BASE_DIR / "resume_codex.py")
    args_list = [
        "-X",
        "utf8",
        f'"{resume_script}"',
        "--session-id",
        f'"{session_id}"',
        "--resets-at",
        str(int(resets_at)),
        "--mode",
        "reset",
        "--task-name",
        f'"{task_name}"',
    ]
    if cwd:
        args_list.extend(["--cwd", f'"{cwd}"'])
    arg_str = " ".join(args_list)

    result: Dict[str, Any] = {
        "ok": True,
        "task_name": task_name,
        "session_id": session_id,
        "run_at_epoch": run_epoch,
        "run_at_local": run_dt.strftime("%Y-%m-%d %H:%M:%S"),
        "wake_to_run": False,
        "dry_run": dry_run,
    }

    if not dry_run:
        iso_local = run_dt.strftime("%Y-%m-%dT%H:%M:%S")
        ps_script = f"""
$ErrorActionPreference = 'Stop'
$taskName = {_ps_quote(task_name)}
$exe = {_ps_quote(python_exe)}
$argStr = {_ps_quote(arg_str)}
$runAt = [datetime]::ParseExact({_ps_quote(iso_local)}, 'yyyy-MM-ddTHH:mm:ss', $null)
$action = New-ScheduledTaskAction -Execute $exe -Argument $argStr
$trigger = New-ScheduledTaskTrigger -Once -At $runAt
$wakeUsed = $true
try {{
  $settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -WakeToRun
  Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
}} catch {{
  $wakeUsed = $false
  $settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
  Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
}}
Write-Output ("WAKE=" + $wakeUsed)
"""
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_script],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=NO_WINDOW,
            timeout=20,
        )
        if proc.returncode != 0:
            result["ok"] = False
            result["error"] = (proc.stderr or proc.stdout).strip()
            log_event("guard.log", f"Failed to schedule {task_name}: {result['error']}")
            return result
        result["wake_to_run"] = "WAKE=True" in (proc.stdout or "")

    st = load_state()
    st.setdefault("scheduled_resumes", {})[task_name] = result
    save_state(st)
    log_event(
        "guard.log",
        f"Scheduled Codex resume task={task_name} session={session_id} run_at={result['run_at_local']} wake={result['wake_to_run']}",
    )
    return result


def schedule_agy_resume(
    conversation_id: str,
    resets_at: int,
    cwd: str = "",
    buffer_seconds: Optional[int] = None,
    dry_run: bool = False,
) -> Dict[str, Any]:
    cfg = load_config()
    buf = int(cfg.get("resume_buffer_seconds", 60) if buffer_seconds is None else buffer_seconds)
    now = int(time.time())
    run_epoch = max(now + 15, int(resets_at) + buf)
    run_dt = datetime.fromtimestamp(run_epoch).astimezone()
    short_id = "".join(c for c in conversation_id if c.isalnum())[:12] or "conv"
    task_name = f"QuotaGuard_Agy_{short_id}"

    python_exe = find_pythonw_exe()
    resume_script = str(BASE_DIR / "resume_agy.py")
    args_list = [
        "-X",
        "utf8",
        f'"{resume_script}"',
        "--conversation-id",
        f'"{conversation_id}"',
        "--resets-at",
        str(int(resets_at)),
        "--mode",
        "reset",
        "--task-name",
        f'"{task_name}"',
    ]
    if cwd:
        args_list.extend(["--cwd", f'"{cwd}"'])
    arg_str = " ".join(args_list)

    result: Dict[str, Any] = {
        "ok": True,
        "tool": "antigravity",
        "task_name": task_name,
        "session_id": conversation_id,
        "conversation_id": conversation_id,
        "run_at_epoch": run_epoch,
        "run_at_local": run_dt.strftime("%Y-%m-%d %H:%M:%S"),
        "wake_to_run": False,
        "dry_run": dry_run,
    }

    if not dry_run:
        iso_local = run_dt.strftime("%Y-%m-%dT%H:%M:%S")
        ps_script = f"""
$ErrorActionPreference = 'Stop'
$taskName = {_ps_quote(task_name)}
$exe = {_ps_quote(python_exe)}
$argStr = {_ps_quote(arg_str)}
$runAt = [datetime]::ParseExact({_ps_quote(iso_local)}, 'yyyy-MM-ddTHH:mm:ss', $null)
$action = New-ScheduledTaskAction -Execute $exe -Argument $argStr
$trigger = New-ScheduledTaskTrigger -Once -At $runAt
$wakeUsed = $true
try {{
  $settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -WakeToRun
  Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
}} catch {{
  $wakeUsed = $false
  $settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
  Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
}}
Write-Output ("WAKE=" + $wakeUsed)
"""
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_script],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=NO_WINDOW,
            timeout=20,
        )
        if proc.returncode != 0:
            result["ok"] = False
            result["error"] = (proc.stderr or proc.stdout).strip()
            log_event("guard.log", f"Failed to schedule {task_name}: {result['error']}")
            return result
        result["wake_to_run"] = "WAKE=True" in (proc.stdout or "")

    st = load_state()
    st.setdefault("scheduled_resumes", {})[task_name] = result
    save_state(st)
    log_event(
        "guard.log",
        f"Scheduled Antigravity resume task={task_name} conv={conversation_id} run_at={result['run_at_local']} wake={result['wake_to_run']}",
    )
    return result


def schedule_claude_resume(
    session_id: str,
    resets_at: int,
    cwd: str = "",
    buffer_seconds: Optional[int] = None,
    dry_run: bool = False,
) -> Dict[str, Any]:
    cfg = load_config()
    buf = int(cfg.get("resume_buffer_seconds", 60) if buffer_seconds is None else buffer_seconds)
    now = int(time.time())
    run_epoch = max(now + 15, int(resets_at) + buf)
    run_dt = datetime.fromtimestamp(run_epoch).astimezone()
    short_id = "".join(c for c in session_id if c.isalnum())[:12] or "session"
    task_name = f"QuotaGuard_Claude_{short_id}"

    python_exe = find_pythonw_exe()
    resume_script = str(BASE_DIR / "resume_claude.py")
    args_list = [
        "-X",
        "utf8",
        f'"{resume_script}"',
        "--session-id",
        f'"{session_id}"',
        "--resets-at",
        str(int(resets_at)),
        "--mode",
        "reset",
        "--task-name",
        f'"{task_name}"',
    ]
    if cwd:
        args_list.extend(["--cwd", f'"{cwd}"'])
    arg_str = " ".join(args_list)

    result: Dict[str, Any] = {
        "ok": True,
        "tool": "claude",
        "task_name": task_name,
        "session_id": session_id,
        "run_at_epoch": run_epoch,
        "run_at_local": run_dt.strftime("%Y-%m-%d %H:%M:%S"),
        "wake_to_run": False,
        "dry_run": dry_run,
    }

    if not dry_run:
        iso_local = run_dt.strftime("%Y-%m-%dT%H:%M:%S")
        ps_script = f"""
$ErrorActionPreference = 'Stop'
$taskName = {_ps_quote(task_name)}
$exe = {_ps_quote(python_exe)}
$argStr = {_ps_quote(arg_str)}
$runAt = [datetime]::ParseExact({_ps_quote(iso_local)}, 'yyyy-MM-ddTHH:mm:ss', $null)
$action = New-ScheduledTaskAction -Execute $exe -Argument $argStr
$trigger = New-ScheduledTaskTrigger -Once -At $runAt
$wakeUsed = $true
try {{
  $settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -WakeToRun
  Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
}} catch {{
  $wakeUsed = $false
  $settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
  Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
}}
Write-Output ("WAKE=" + $wakeUsed)
"""
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_script],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=NO_WINDOW,
            timeout=20,
        )
        if proc.returncode != 0:
            result["ok"] = False
            result["error"] = (proc.stderr or proc.stdout).strip()
            log_event("guard.log", f"Failed to schedule {task_name}: {result['error']}")
            return result
        result["wake_to_run"] = "WAKE=True" in (proc.stdout or "")

    st = load_state()
    st.setdefault("scheduled_resumes", {})[task_name] = result
    save_state(st)
    log_event(
        "guard.log",
        f"Scheduled Claude resume task={task_name} session={session_id} run_at={result['run_at_local']} wake={result['wake_to_run']}",
    )
    return result


def find_pythonw_exe() -> str:
    py = Path(sys.executable)
    pyw = py.with_name("pythonw.exe")
    if pyw.is_file():
        return str(pyw)
    return str(py)


def cleanup_scheduled_task(task_name: str) -> None:
    if not task_name:
        return
    try:
        subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-Command",
                f"Unregister-ScheduledTask -TaskName {_ps_quote(task_name)} -Confirm:$false -ErrorAction SilentlyContinue",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=NO_WINDOW,
            timeout=15,
        )
    except Exception:
        pass


def launch_independent_task(
    task_name: str, executable: str, args_str: str
) -> bool:
    """Launch a process via Windows Task Scheduler so it survives parent Job Object exit."""
    ps_script = f"""
$ErrorActionPreference = 'Stop'
$taskName = {_ps_quote(task_name)}
$exe = {_ps_quote(executable)}
$argStr = {_ps_quote(args_str)}
$action = New-ScheduledTaskAction -Execute $exe -Argument $argStr
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -MultipleInstances Parallel
Register-ScheduledTask -TaskName $taskName -Action $action -Settings $settings -Force | Out-Null
Start-ScheduledTask -TaskName $taskName
"""
    try:
        proc = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-Command",
                ps_script,
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=NO_WINDOW,
            timeout=20,
        )
        if proc.returncode != 0:
            log_event(
                "guard.log",
                f"launch_independent_task failed ({task_name}): {(proc.stderr or proc.stdout).strip()}",
            )
            return False
        return True
    except Exception as exc:
        log_event("guard.log", f"launch_independent_task exception ({task_name}): {exc}")
        return False


def show_windows_notification(title: str, message: str) -> None:
    """Display a native Windows desktop tray balloon notification on the PC."""
    if sys.platform != "win32":
        return
    ps_script = f"""
Add-Type -AssemblyName System.Windows.Forms, System.Drawing
$ni = New-Object System.Windows.Forms.NotifyIcon
$ni.Icon = [System.Drawing.SystemIcons]::Information
$ni.BalloonTipIcon = [System.Windows.Forms.ToolTipIcon]::Info
$ni.BalloonTipTitle = {_ps_quote(title)}
$ni.BalloonTipText = {_ps_quote(message)}
$ni.Visible = $true
$ni.ShowBalloonTip(7000)
Start-Sleep -Milliseconds 7500
$ni.Dispose()
"""
    try:
        subprocess.run(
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
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=NO_WINDOW,
            timeout=15,
        )
    except Exception as exc:
        log_event("guard.log", f"show_windows_notification failed: {exc}")


def spawn_approval_dialog(
    tool: str,
    session_id: str,
    remaining_percent: float,
    used_percent: float,
    resets_at: int,
    cwd: str = "",
    weekly_used_percent: Optional[float] = None,
    project_name: str = "",
) -> bool:
    cfg = load_config()
    cooldown = float(cfg.get("dialog_cooldown_seconds", 30))
    reset_key = normalize_reset_bucket(int(resets_at))
    if not can_spawn_dialog(tool, session_id, reset_key, cooldown):
        log_event("guard.log", f"Skipped duplicate dialog for {tool}:{session_id}")
        return False

    dialog_script = BASE_DIR / "approval_dialog.ps1"
    if not dialog_script.exists():
        log_event("guard.log", f"Missing approval dialog script: {dialog_script}")
        return False

    proj = project_name.strip() or get_project_name(cwd)
    mark_dialog_state(tool, session_id, reset_key, is_open=True)
    # Launch via pythonw.exe -> guard_core.py run-dialog so ZERO console window flashes
    guard_script = BASE_DIR / "guard_core.py"
    task_name = "QuotaGuard_ApprovalDialog"
    args = [
        "-X",
        "utf8",
        f'"{guard_script}"',
        "run-dialog",
        "--tool",
        tool,
        "--session-id",
        f'"{session_id}"',
        "--project",
        f'"{proj}"',
        "--remaining",
        f"{remaining_percent:.1f}",
        "--used",
        f"{used_percent:.1f}",
        "--resets-at",
        str(int(resets_at)),
        "--buffer-seconds",
        str(int(cfg.get("resume_buffer_seconds", 60))),
        "--cwd",
        f'"{cwd or ""}"',
        "--self-task-name",
        f'"{task_name}"',
    ]
    if weekly_used_percent is not None:
        args.extend(["--weekly-used", f"{weekly_used_percent:.1f}"])

    ok = launch_independent_task(task_name, find_pythonw_exe(), " ".join(args))
    if ok:
        log_event(
            "guard.log",
            f"Launched windowless approval dialog for tool={tool} project={proj} session={session_id} remaining={remaining_percent:.1f}%",
        )
        return True
    mark_dialog_state(tool, session_id, reset_key, is_open=False)
    return False


def spawn_mobile_notification(
    tool: str,
    session_id: str,
    remaining_percent: float,
    used_percent: float,
    resets_at: int,
    cwd: str = "",
    weekly_used_percent: Optional[float] = None,
    project_name: str = "",
    reset_key: str = "",
) -> bool:
    """Trigger independent background mobile notification (Gmail + IMAP watcher)."""
    cfg = load_config()
    notif_cfg = cfg.get("notifications", {}).get("chatgpt_gmail_trigger", {})
    if not notif_cfg.get("enabled", False):
        return False
    if tool == "codex" and not notif_cfg.get("notify_codex", True):
        return False
    if tool == "antigravity" and not notif_cfg.get("notify_antigravity", True):
        return False
    if tool == "claude" and not notif_cfg.get("notify_claude", True):
        return False

    rk = reset_key or normalize_reset_bucket(int(resets_at))
    st = load_state()
    dedup_key = f"{tool}:{session_id}:{rk}"
    if dedup_key in st.get("sent_notifications", {}):
        return False

    notify_script = BASE_DIR / "notify_mobile.py"
    if not notify_script.exists():
        return False

    proj = project_name.strip() or get_project_name(cwd)
    args = [
        "-X",
        "utf8",
        f'"{notify_script}"',
        "--tool",
        tool,
        "--session-id",
        f'"{session_id}"',
        "--cwd",
        f'"{cwd or ""}"',
        "--project",
        f'"{proj}"',
        "--remaining",
        f"{remaining_percent:.1f}",
        "--used",
        f"{used_percent:.1f}",
        "--resets-at",
        str(int(resets_at)),
        "--reset-key",
        f'"{rk}"',
    ]
    if weekly_used_percent is not None:
        args.extend(["--weekly-used", f"{weekly_used_percent:.1f}"])

    task_slot = f"QuotaGuard_MobileNotify_{tool}"
    ok = launch_independent_task(task_slot, find_pythonw_exe(), " ".join(args))
    if ok:
        log_event(
            "guard.log",
            f"Launched independent mobile notification tool={tool} project={proj} session={session_id}",
        )
    return ok


def spawn_agy_quota_refresh(min_interval_seconds: float = 20.0) -> bool:
    """Trigger a non-blocking hidden `agy.exe` quota refresh via Task Scheduler."""
    st = load_state()
    ref = st.get("agy_refresh", {})
    now = time.time()
    if ref.get("running") and (now - float(ref.get("started_at", 0))) < 25:
        return False
    if (now - float(ref.get("started_at", 0))) < min_interval_seconds:
        return False

    refresh_script = BASE_DIR / "refresh_agy_quota.py"
    if not refresh_script.exists():
        return False

    st.setdefault("agy_refresh", {})["started_at"] = now
    save_state(st)

    task_name = "QuotaGuard_AgyRefresh"
    args = f'-X utf8 "{refresh_script}" --timeout 16 --self-task-name "{task_name}"'
    ok = launch_independent_task(task_name, find_pythonw_exe(), args)
    if ok:
        log_event("guard.log", "Launched independent hidden Antigravity quota refresh")
    return ok


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="Quota Guard shared CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status", help="Show live Codex and Antigravity quota status")

    p_app = sub.add_parser("approve", help="Approve continuing in the current 5h window")
    p_app.add_argument("--tool", required=True, choices=["codex", "antigravity", "claude"])
    p_app.add_argument("--reset-key", required=True)
    p_app.add_argument("--note", default="user-approved")

    p_sched = sub.add_parser("schedule-codex", help="Schedule Codex resume after reset")
    p_sched.add_argument("--session-id", required=True)
    p_sched.add_argument("--resets-at", required=True, type=int)
    p_sched.add_argument("--cwd", default="")
    p_sched.add_argument("--buffer-seconds", type=int, default=None)
    p_sched.add_argument("--dry-run", action="store_true")

    p_sched_agy = sub.add_parser("schedule-agy", help="Schedule Antigravity CLI resume after reset")
    p_sched_agy.add_argument("--conversation-id", required=True)
    p_sched_agy.add_argument("--resets-at", required=True, type=int)
    p_sched_agy.add_argument("--cwd", default="")
    p_sched_agy.add_argument("--buffer-seconds", type=int, default=None)
    p_sched_agy.add_argument("--dry-run", action="store_true")

    p_sched_claude = sub.add_parser("schedule-claude", help="Schedule Claude Code resume after reset")
    p_sched_claude.add_argument("--session-id", required=True)
    p_sched_claude.add_argument("--resets-at", required=True, type=int)
    p_sched_claude.add_argument("--cwd", default="")
    p_sched_claude.add_argument("--buffer-seconds", type=int, default=None)
    p_sched_claude.add_argument("--dry-run", action="store_true")

    p_cd = sub.add_parser("clear-dialog", help="Mark approval dialog closed")
    p_cd.add_argument("--tool", required=True)
    p_cd.add_argument("--session-id", required=True)
    p_cd.add_argument("--reset-key", default="")

    p_ro = sub.add_parser("reset-overrides", help="Clear overrides")
    p_ro.add_argument("--tool", choices=["codex", "antigravity", "claude"], default=None)

    p_dlg = sub.add_parser("run-dialog", help="Run WPF approval dialog with zero console flash")
    p_dlg.add_argument("--tool", required=True)
    p_dlg.add_argument("--session-id", required=True)
    p_dlg.add_argument("--project", default="현재 작업")
    p_dlg.add_argument("--remaining", required=True)
    p_dlg.add_argument("--used", required=True)
    p_dlg.add_argument("--resets-at", required=True)
    p_dlg.add_argument("--buffer-seconds", default="60")
    p_dlg.add_argument("--cwd", default="")
    p_dlg.add_argument("--weekly-used", default="")
    p_dlg.add_argument("--self-task-name", default="")

    args = parser.parse_args()
    cfg = load_config()

    if args.cmd == "status":
        out = {
            "config": cfg,
            "codex": read_codex_rate_limit(),
            "antigravity": read_agy_quota(
                max_age_seconds=cfg.get("agy_quota_max_age_seconds", 900)
            ),
            "claude": read_claude_quota(
                max_age_seconds=cfg.get("claude_quota_max_age_seconds", 900)
            ),
            "codex_exe": find_codex_exe(),
            "agy_exe": find_agy_exe(),
            "claude_exe": find_claude_exe(),
            "state": load_state(),
        }
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "approve":
        res = approve_window(args.tool, args.reset_key, note=args.note)
        print(json.dumps({"ok": True, "override": res}, ensure_ascii=False))
        return 0

    if args.cmd == "schedule-codex":
        res = schedule_codex_resume(
            session_id=args.session_id,
            resets_at=args.resets_at,
            cwd=args.cwd,
            buffer_seconds=args.buffer_seconds,
            dry_run=args.dry_run,
        )
        print(json.dumps(res, ensure_ascii=False))
        return 0 if res.get("ok") else 1

    if args.cmd == "schedule-agy":
        res = schedule_agy_resume(
            conversation_id=args.conversation_id,
            resets_at=args.resets_at,
            cwd=args.cwd,
            buffer_seconds=args.buffer_seconds,
            dry_run=args.dry_run,
        )
        print(json.dumps(res, ensure_ascii=False))
        return 0 if res.get("ok") else 1

    if args.cmd == "schedule-claude":
        res = schedule_claude_resume(
            session_id=args.session_id,
            resets_at=args.resets_at,
            cwd=args.cwd,
            buffer_seconds=args.buffer_seconds,
            dry_run=args.dry_run,
        )
        print(json.dumps(res, ensure_ascii=False))
        return 0 if res.get("ok") else 1

    if args.cmd == "clear-dialog":
        mark_dialog_state(args.tool, args.session_id, args.reset_key, is_open=False)
        print(json.dumps({"ok": True}))
        return 0

    if args.cmd == "reset-overrides":
        clear_overrides(args.tool)
        print(json.dumps({"ok": True}))
        return 0

    if args.cmd == "run-dialog":
        dialog_script = BASE_DIR / "approval_dialog.ps1"
        py_exe = str(Path(sys.executable).with_name("python.exe"))
        if not Path(py_exe).is_file():
            py_exe = sys.executable
        cmd = [
            "powershell.exe",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-STA",
            "-File",
            str(dialog_script),
            "-Tool",
            args.tool,
            "-SessionId",
            args.session_id,
            "-ProjectName",
            args.project,
            "-RemainingPercent",
            str(args.remaining),
            "-UsedPercent",
            str(args.used),
            "-ResetsAt",
            str(args.resets_at),
            "-BufferSeconds",
            str(args.buffer_seconds),
            "-Cwd",
            args.cwd,
            "-PythonExe",
            py_exe,
            "-BaseDir",
            str(BASE_DIR),
        ]
        if args.weekly_used:
            cmd.extend(["-WeeklyUsedPercent", str(args.weekly_used)])
        try:
            subprocess.run(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=NO_WINDOW,
            )
        finally:
            if args.self_task_name:
                cleanup_scheduled_task(args.self_task_name)
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
