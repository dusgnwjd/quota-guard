# Quota Guard

**Codex · Antigravity · Claude Code 5시간 사용량 한도 자동 보호 + 1클릭 승인 + 리셋 직후 자동 재개 + 모바일 Gmail 원격 제어**

> Automatically pauses **OpenAI Codex**, **Google Antigravity** (Desktop App & CLI), and **Claude Code** right before hitting their rolling **5-hour usage limit** (default: **10% remaining**), asks for your **1-click approval** on PC or via **mobile Gmail reply**, and automatically resumes the exact session right after the quota resets.

---

## 주요 기능 (Features)

| 도구 | 공식 5시간 한도 감지 | 일시 중지 (Pause) | PC 1클릭 승인 | 모바일 알림 & 원격 답장 | 리셋 직후 자동 재개 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **OpenAI Codex** *(Desktop App & CLI)* | `~/.codex/sessions/**/rollout-*.jsonl` 공식 `rate_limits.primary` (`300m`) | `PostToolUse` (`continue: false`) & `UserPromptSubmit` | Windows WPF 1클릭 승인 창 | Gmail 푸시 + 답장 (`RESUME`/`CONTINUE`/`PAUSE`) + ChatGPT 앱 Codex 탭 | Windows 작업 스케줄러 (`WakeToRun`) → `codex queue --thread --resume` |
| **Google Antigravity** *(Desktop App & CLI)* | 공식 `agy` CLI `statusLine` `quota` (`gemini-5h`, `3p-5h`) + Desktop App용 숨김 자동 갱신(0 토큰) | `PreInvocation` 훅 | 대화창 내장 `ask_question` 1클릭 버튼 | Gmail 푸시 + 원격 답장 (`RESUME`/`CONTINUE`/`PAUSE`) | 내장 `schedule` 도구 (App 동일 대화 자동 기상) / 작업 스케줄러 → `agy --conversation -p` |
| **Claude Code** | 공식 `statusLine` `rate_limits.five_hour` / `seven_day` | `PostToolUse` (`continue: false`) & `UserPromptSubmit` | Windows WPF 1클릭 승인 창 | Gmail 푸시 + 원격 답장 (`RESUME`/`CONTINUE`/`PAUSE`) | Windows 작업 스케줄러 (`WakeToRun`) → `claude --resume <id> -p` |

### 핵심 설계 특징
- **상주 데몬 없음 (평소 CPU / RAM 점유 0):** 훅은 이벤트 시점에만 수십 ms 실행되고 종료되며, IMAP 원격 답장 감시기(`imap_reply_watcher.py`)도 한도 임박 시에만 임시 실행되었다가 응답 수신 또는 리셋 통과 시 즉시 자동 종료됩니다.
- **5시간 창 단위 자동 예외 해제 (`resets_at` 바인딩):** *"지금 계속 진행"*을 승인하면 **이번 5시간 창에서만** 재알림을 끄고, 다음 5시간 창이 열리면 자동으로 가드가 다시 활성화됩니다.
- **버킷 독립 보호 (Antigravity):** `gemini-5h`와 `3p-5h`(Claude/파트너 모델)를 분리 추적합니다.
- **로컬 보안:** Gmail 앱 비밀번호는 평문으로 저장하지 않고 **Windows DPAPI**(`state/gmail_app_password.dpapi`)로 현재 Windows 계정 전용 암호화 저장합니다. 원격 답장은 **본인 발신자 주소 + 1회용 요청 코드(`[QG-xxxxxxxx]`) + 인용문 제거 파싱**으로 검증합니다.

---

## 빠른 설치 (Quick Start — Windows)

### 1. 저장소 클론 및 1줄 설치
```powershell
git clone https://github.com/dusgnwjd/quota-guard.git
cd quota-guard

# 전체 설치 (Codex + Antigravity + Claude Code)
python -X utf8 install.py

# 또는 원하는 도구만 선택 설치
python -X utf8 install.py --tools codex,antigravity
python -X utf8 install.py --tools claude
```

`install.py`는 기존 설정 파일의 다른 훅/설정을 덮어쓰지 않고 안전하게 병합합니다:
- Codex: `~/.codex/hooks.json`
- Antigravity: `~/.gemini/config/hooks.json`, `~/.gemini/antigravity-cli/settings.json`
- Claude Code: `~/.claude/settings.json`
- 로컬 설정: `config.example.json` → `config.json` (`.gitignore` 제외)

### 2. 도구별 1회 확인 사항
- **Codex:** Codex Desktop 앱을 완전히 종료 후 재실행하고 **Settings → Hooks** (또는 CLI `/hooks`)에서 새 훅 2개를 **신뢰(Trust)** 승인합니다.
- **Antigravity Desktop App 사용자:** 공식 5시간 잔여량 숨김 갱신을 위해 [Antigravity CLI (`agy`)](https://antigravity.google/docs/getting-started)를 1회 설치해 두세요 (`irm https://antigravity.google/cli/install.ps1 | iex`). 평소 작업은 CLI를 열지 않고 Antigravity Desktop App 그대로 하시면 됩니다.
- **Claude Code:** Claude Code(Pro/Max 구독)를 실행하면 하단 상태줄에 `QuotaGuard 5h 잔여 XX.X%`가 표시되며 잔여 10% 이하에서 자동 작동합니다.

### 3. (선택) 모바일 Gmail 푸시 알림 & 원격 답장 설정
외출 중에도 폰으로 알림을 받고 Gmail 답장(`리셋 후 재개` / `지금 계속` / `중지 유지`)으로 집 PC를 원격 제어하려면:

1. Gmail 웹 설정 → **전달 및 POP/IMAP**에서 **IMAP 사용** 활성화
2. [Google 앱 비밀번호](https://myaccount.google.com/apppasswords)에서 16자리 발급
3. PowerShell에서 보안 입력창 실행:
   ```powershell
   powershell -STA -ExecutionPolicy Bypass -File .\setup_gmail_alert.ps1
   ```
   - `Ctrl+V`로 16자리 앱 비밀번호를 붙여넣으면 DPAPI 암호화 저장, IMAP 로그인 확인, 테스트 메일 발송까지 한 번에 검증됩니다.

---

## 설정 (`config.json`)

`config.json`에서 임계치와 동작을 자유롭게 조정할 수 있습니다:

```json
{
  "enabled": true,
  "remaining_threshold_percent": 10.0,
  "resume_buffer_seconds": 60,
  "dialog_cooldown_seconds": 30,
  "antigravity": {
    "resume_extra_args": []
  },
  "claude": {
    "resume_extra_args": []
  }
}
```
- `remaining_threshold_percent`: 기본 `10.0` (5시간 한도 잔여 10% 이하 = 사용률 90% 이상에서 중지)
- `resume_buffer_seconds`: 기본 `60` (리셋 시각 + 60초 뒤에 자동 재개)
- `resume_extra_args`: 비대화형(`-p`) 원격 재개 시 추가할 CLI 플래그 (예: Antigravity `["--mode", "auto"]` 등, 기본값은 안전을 위해 빈 배열 `[]`)

---

## 자주 쓰는 명령어

```powershell
# Codex / Antigravity / Claude Code 실시간 5시간 한도 및 가드 상태 조회
python -X utf8 guard_core.py status

# 예외 승인(override) 초기화
python -X utf8 guard_core.py reset-overrides

# 모바일 알림 + 10분 안전 원격 답장 왕복 테스트
python -X utf8 notify_mobile.py --live-reply-test --tool codex --project "테스트" --remaining 8.5 --used 91.5

# 전체 자동화 테스트 실행
python -X utf8 test_quota_guard.py

# 설치 제거 (기존 다른 훅/설정은 보존)
python -X utf8 install.py --uninstall --tools all
```

---

## 프로젝트 구조

```text
quota-guard/
├── install.py               # Codex / Antigravity / Claude Code 범용 설치·제거기
├── config.example.json      # 기본 설정 템플릿 (개인 config.json은 .gitignore 제외)
├── guard_core.py            # 공통 상태/쿼터 파싱/Windows 작업 스케줄러/데스크톱 알림 코어
├── codex_hook.py            # Codex PostToolUse / UserPromptSubmit 훅
├── resume_codex.py          # Codex 자동 재개 실행기 (codex queue --resume / exec resume)
├── agy_statusline.py        # Antigravity CLI 공식 statusLine 쿼터 캐시
├── agy_hook.py              # Antigravity Desktop App & CLI PreInvocation 훅
├── refresh_agy_quota.py     # Antigravity Desktop App용 숨김 공식 쿼터 갱신기 (0 토큰)
├── resume_agy.py            # Antigravity 자동 재개 실행기 (agy --conversation -p)
├── claude_statusline.py     # Claude Code 공식 statusLine rate_limits 캐시
├── claude_hook.py           # Claude Code PostToolUse / UserPromptSubmit 훅
├── resume_claude.py         # Claude Code 자동 재개 실행기 (claude --resume -p)
├── approval_dialog.ps1      # Windows WPF 1클릭 승인 팝업 창 (Codex / Claude Code)
├── notify_mobile.py         # 모바일 Gmail 알림 발송기 (요청 코드 + 중복 방지)
├── imap_reply_watcher.py    # 임시 IMAP 원격 답장 감시기 (응답/리셋 시 자동 종료)
├── setup_gmail_alert.ps1    # Windows DPAPI 앱 비밀번호 안전 등록 GUI
└── test_quota_guard.py      # 전체 자동화 테스트 스위트
```

## License

[MIT](LICENSE)
