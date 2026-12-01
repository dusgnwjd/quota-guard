#!/usr/bin/env python3
"""Universal installer / uninstaller for Quota Guard (Codex, Antigravity, Claude Code).

Safely merges hook and statusLine entries into user config files without
overwriting unrelated settings or hooks. Always writes UTF-8 without BOM.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, List

BASE_DIR = Path(__file__).resolve().parent


def _read_json(path: Path) -> Dict[str, Any]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _write_json(path: Path, data: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )


def _py_cmd(python_exe: str, script_name: str) -> str:
    script = str(BASE_DIR / script_name)
    py = f'"{python_exe}"' if " " in python_exe else python_exe
    sc = f'"{script}"' if " " in script else script
    return f"{py} -X utf8 {sc}"


def _strip_script_entries(groups: List[Any], script_marker: str) -> List[Any]:
    cleaned: List[Any] = []
    for grp in groups:
        if not isinstance(grp, dict):
            cleaned.append(grp)
            continue
        hooks = grp.get("hooks")
        if not isinstance(hooks, list):
            cleaned.append(grp)
            continue
        kept = [
            h
            for h in hooks
            if not (
                isinstance(h, dict)
                and (
                    script_marker in str(h.get("command", ""))
                    or script_marker in str(h.get("commandWindows", ""))
                )
            )
        ]
        if kept:
            new_grp = dict(grp)
            new_grp["hooks"] = kept
            cleaned.append(new_grp)
    return cleaned


def install_codex(home: Path, python_exe: str) -> Path:
    hooks_path = home / ".codex" / "hooks.json"
    data = _read_json(hooks_path)
    data.setdefault("description", "5-hour quota guard with 1-click pause/resume approval")
    hooks = data.setdefault("hooks", {})
    cmd = _py_cmd(python_exe, "codex_hook.py")

    for event_name, matcher in (("UserPromptSubmit", None), ("PostToolUse", ".*"), ("Stop", None)):
        existing = hooks.get(event_name, [])
        if not isinstance(existing, list):
            existing = []
        existing = _strip_script_entries(existing, "codex_hook.py")
        entry: Dict[str, Any] = {
            "hooks": [
                {
                    "type": "command",
                    "command": cmd,
                    "commandWindows": cmd,
                    "timeout": 15,
                    "statusMessage": "Checking Codex 5-hour quota...",
                }
            ]
        }
        if matcher is not None:
            entry["matcher"] = matcher
        existing.append(entry)
        hooks[event_name] = existing

    _write_json(hooks_path, data)
    return hooks_path


def uninstall_codex(home: Path) -> None:
    hooks_path = home / ".codex" / "hooks.json"
    if not hooks_path.exists():
        return
    data = _read_json(hooks_path)
    hooks = data.get("hooks")
    if isinstance(hooks, dict):
        for ev in ("UserPromptSubmit", "PostToolUse", "Stop"):
            if isinstance(hooks.get(ev), list):
                hooks[ev] = _strip_script_entries(hooks[ev], "codex_hook.py")
                if not hooks[ev]:
                    hooks.pop(ev, None)
    _write_json(hooks_path, data)


def install_antigravity(home: Path, python_exe: str) -> tuple[Path, Path]:
    hooks_path = home / ".gemini" / "config" / "hooks.json"
    hdata = _read_json(hooks_path)
    hdata["quota-guard"] = {
        "enabled": True,
        "PreInvocation": [
            {
                "type": "command",
                "command": _py_cmd(python_exe, "agy_hook.py"),
                "timeout": 15,
            }
        ],
    }
    _write_json(hooks_path, hdata)

    cli_settings = home / ".gemini" / "antigravity-cli" / "settings.json"
    sdata = _read_json(cli_settings)
    sdata["statusLine"] = {
        "type": "command",
        "command": _py_cmd(python_exe, "agy_statusline.py"),
        "enabled": True,
        "stack_with_default": True,
    }
    _write_json(cli_settings, sdata)
    return hooks_path, cli_settings


def uninstall_antigravity(home: Path) -> None:
    hooks_path = home / ".gemini" / "config" / "hooks.json"
    if hooks_path.exists():
        hdata = _read_json(hooks_path)
        hdata.pop("quota-guard", None)
        _write_json(hooks_path, hdata)

    cli_settings = home / ".gemini" / "antigravity-cli" / "settings.json"
    if cli_settings.exists():
        sdata = _read_json(cli_settings)
        sl = sdata.get("statusLine")
        if isinstance(sl, dict) and "agy_statusline.py" in str(sl.get("command", "")):
            sdata.pop("statusLine", None)
            _write_json(cli_settings, sdata)


def install_claude(home: Path, python_exe: str) -> Path:
    settings_path = home / ".claude" / "settings.json"
    data = _read_json(settings_path)
    data["statusLine"] = {
        "type": "command",
        "command": _py_cmd(python_exe, "claude_statusline.py"),
    }
    hooks = data.setdefault("hooks", {})
    cmd = _py_cmd(python_exe, "claude_hook.py")

    for event_name, matcher in (("UserPromptSubmit", None), ("PostToolUse", ".*"), ("Stop", None)):
        existing = hooks.get(event_name, [])
        if not isinstance(existing, list):
            existing = []
        existing = _strip_script_entries(existing, "claude_hook.py")
        entry: Dict[str, Any] = {
            "hooks": [
                {
                    "type": "command",
                    "command": cmd,
                    "timeout": 15,
                }
            ]
        }
        if matcher is not None:
            entry["matcher"] = matcher
        existing.append(entry)
        hooks[event_name] = existing

    _write_json(settings_path, data)
    return settings_path


def uninstall_claude(home: Path) -> None:
    settings_path = home / ".claude" / "settings.json"
    if not settings_path.exists():
        return
    data = _read_json(settings_path)
    sl = data.get("statusLine")
    if isinstance(sl, dict) and "claude_statusline.py" in str(sl.get("command", "")):
        data.pop("statusLine", None)
    hooks = data.get("hooks")
    if isinstance(hooks, dict):
        for ev in ("UserPromptSubmit", "PostToolUse", "Stop"):
            if isinstance(hooks.get(ev), list):
                hooks[ev] = _strip_script_entries(hooks[ev], "claude_hook.py")
                if not hooks[ev]:
                    hooks.pop(ev, None)
    _write_json(settings_path, data)


def ensure_config() -> Path:
    cfg = BASE_DIR / "config.json"
    example = BASE_DIR / "config.example.json"
    if not cfg.exists() and example.exists():
        shutil.copyfile(example, cfg)
    return cfg


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(description="Install or uninstall Quota Guard")
    parser.add_argument(
        "--tools",
        default="all",
        help="Comma-separated tools: codex,antigravity,claude or all (default: all)",
    )
    parser.add_argument("--uninstall", action="store_true")
    parser.add_argument("--home", default="", help="Override user home dir (for testing)")
    parser.add_argument("--python", default="", help="Override Python executable path")
    args = parser.parse_args()

    home = Path(args.home).resolve() if args.home else Path.home()
    python_exe = args.python or sys.executable

    if args.tools.strip().lower() == "all":
        selected = ["codex", "antigravity", "claude"]
    else:
        selected = [t.strip().lower() for t in args.tools.split(",") if t.strip()]

    valid = {"codex", "antigravity", "claude"}
    unknown = [t for t in selected if t not in valid]
    if unknown:
        print(f"Unknown tool(s): {', '.join(unknown)}. Valid: codex, antigravity, claude")
        return 1

    if args.uninstall:
        for t in selected:
            if t == "codex":
                uninstall_codex(home)
                print("Removed Quota Guard from Codex hooks.")
            elif t == "antigravity":
                uninstall_antigravity(home)
                print("Removed Quota Guard from Antigravity hooks & statusLine.")
            elif t == "claude":
                uninstall_claude(home)
                print("Removed Quota Guard from Claude Code settings.")
        return 0

    cfg_path = ensure_config()
    print(f"Config ready: {cfg_path}")

    for t in selected:
        if t == "codex":
            p = install_codex(home, python_exe)
            print(f"[Codex] Installed hooks -> {p}")
            print("  -> Remember: restart Codex and trust the hook once via Settings > Hooks or `/hooks`.")
        elif t == "antigravity":
            hp, sp = install_antigravity(home, python_exe)
            print(f"[Antigravity] Installed hook -> {hp}")
            print(f"[Antigravity CLI] Installed statusLine -> {sp}")
        elif t == "claude":
            p = install_claude(home, python_exe)
            print(f"[Claude Code] Installed statusLine & hooks -> {p}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
