param(
    [string]$GmailAddress = ""
)

$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName PresentationFramework, PresentationCore, WindowsBase

$baseDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$configPath = Join-Path $baseDir "config.json"
$exampleConfigPath = Join-Path $baseDir "config.example.json"
$stateDir = Join-Path $baseDir "state"
$secretPath = Join-Path $stateDir "gmail_app_password.dpapi"

$pythonCmd = Get-Command python -ErrorAction SilentlyContinue
if (-not $pythonCmd) { $pythonCmd = Get-Command python3 -ErrorAction SilentlyContinue }
if (-not $pythonCmd) { $pythonCmd = Get-Command py -ErrorAction SilentlyContinue }
if (-not $pythonCmd) { throw "Python 3 executable was not found on PATH." }
$pythonExe = $pythonCmd.Source

if (-not (Test-Path $stateDir)) {
    New-Item -ItemType Directory -Path $stateDir -Force | Out-Null
}
if (-not (Test-Path $configPath) -and (Test-Path $exampleConfigPath)) {
    Copy-Item $exampleConfigPath $configPath
}

$cfg = Get-Content $configPath -Raw -Encoding UTF8 | ConvertFrom-Json
$defaultEmail = if ($GmailAddress) { $GmailAddress } else { $cfg.notifications.chatgpt_gmail_trigger.gmail_address }

$xaml = @"
<Window xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
        xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
        Title="QuotaGuard Gmail 앱 비밀번호 설정"
        Width="470" SizeToContent="Height"
        WindowStartupLocation="CenterScreen"
        ResizeMode="NoResize"
        Topmost="True"
        Background="#1E1E24" Foreground="#F3F4F6"
        FontFamily="Malgun Gothic, Segoe UI">
    <Border Padding="22" BorderBrush="#3B3B47" BorderThickness="1">
        <StackPanel>
            <TextBlock Text="🔐 Gmail 앱 비밀번호 안전 등록 (DPAPI)" FontSize="16" FontWeight="Bold" Foreground="#60A5FA" Margin="0,0,0,8"/>
            <TextBlock Text="Google 16자리 앱 비밀번호를 Ctrl+V로 바로 붙여넣으세요. 공백은 자동 제거되며 Windows 계정 전용으로 암호화 저장됩니다." FontSize="12.5" Foreground="#D1D5DB" TextWrapping="Wrap" Margin="0,0,0,14"/>

            <TextBlock Text="Gmail 주소" FontSize="12" Foreground="#9CA3AF" Margin="0,0,0,4"/>
            <TextBox Name="EmailBox" Height="32" Padding="8,5" FontSize="13" Background="#2A2A34" Foreground="#F9FAFB" BorderBrush="#4B5563" Margin="0,0,0,12"/>

            <TextBlock Text="Google 앱 비밀번호 (16자리 영문, Ctrl+V 가능)" FontSize="12" Foreground="#9CA3AF" Margin="0,0,0,4"/>
            <PasswordBox Name="PwBox" Height="34" Padding="8,6" FontSize="13.5" Background="#2A2A34" Foreground="#F9FAFB" BorderBrush="#4B5563" Margin="0,0,0,8"/>

            <TextBlock Name="ErrText" FontSize="12" Foreground="#F87171" TextWrapping="Wrap" Margin="0,0,0,10" Visibility="Collapsed"/>

            <StackPanel Orientation="Horizontal" HorizontalAlignment="Right" Margin="0,6,0,0">
                <Button Name="BtnCancel" Width="88" Height="34" Margin="0,0,8,0" Background="#374151" Foreground="#E5E7EB" BorderThickness="0" Content="취소" Cursor="Hand"/>
                <Button Name="BtnSave" Width="150" Height="34" Background="#2563EB" Foreground="White" FontWeight="SemiBold" BorderThickness="0" Content="암호화 저장 및 테스트" Cursor="Hand"/>
            </StackPanel>
        </StackPanel>
    </Border>
</Window>
"@

$reader = New-Object System.Xml.XmlNodeReader ([xml]$xaml)
$window = [Windows.Markup.XamlReader]::Load($reader)

$emailBox = $window.FindName("EmailBox")
$pwBox = $window.FindName("PwBox")
$errText = $window.FindName("ErrText")
$btnCancel = $window.FindName("BtnCancel")
$btnSave = $window.FindName("BtnSave")

$emailBox.Text = $defaultEmail
$script:savedEmail = $null
$script:savedPlain = $null

$window.Add_Loaded({ $pwBox.Focus() | Out-Null })

$btnCancel.Add_Click({ $window.DialogResult = $false; $window.Close() })
$btnSave.Add_Click({
    $em = $emailBox.Text.Trim()
    $raw = $pwBox.Password
    $clean = ($raw -replace '\s+', '')
    if (-not $em -or $em -notmatch '^[^@\s]+@[^@\s]+\.[^@\s]+$') {
        $errText.Text = "올바른 Gmail 주소를 입력해 주세요."
        $errText.Visibility = "Visible"
        return
    }
    if ($clean -notmatch '^[A-Za-z]{16}$') {
        $errText.Text = "16자리 영문 앱 비밀번호가 아닙니다 (현재 공백 제외 $($clean.Length)자). 다시 복사해서 Ctrl+V로 붙여넣어 주세요."
        $errText.Visibility = "Visible"
        $pwBox.Clear()
        $pwBox.Focus() | Out-Null
        return
    }
    $script:savedEmail = $em
    $script:savedPlain = $clean
    $window.DialogResult = $true
    $window.Close()
})

$ok = $window.ShowDialog()
if (-not $ok -or -not $script:savedPlain) {
    Write-Host "취소되었습니다." -ForegroundColor Yellow
    exit 1
}

try {
    $cleanSec = ConvertTo-SecureString $script:savedPlain -AsPlainText -Force
    $encrypted = ConvertFrom-SecureString $cleanSec
} finally {
    $script:savedPlain = $null
}

[System.IO.File]::WriteAllText($secretPath, $encrypted, (New-Object System.Text.UTF8Encoding($false)))

$cfg.notifications.chatgpt_gmail_trigger.enabled = $true
$cfg.notifications.chatgpt_gmail_trigger.gmail_address = $script:savedEmail
$cfg.notifications.chatgpt_gmail_trigger.recipient_address = $script:savedEmail
$jsonOut = $cfg | ConvertTo-Json -Depth 10
[System.IO.File]::WriteAllText($configPath, $jsonOut + "`n", (New-Object System.Text.UTF8Encoding($false)))

Write-Host "✅ DPAPI 암호화 저장 완료 (16자리 검증 통과): $secretPath" -ForegroundColor Green

Write-Host "1) Gmail IMAP 로그인 확인 중..." -ForegroundColor Cyan
& $pythonExe -X utf8 -c "
import sys, imaplib
sys.path.insert(0, r'$baseDir')
import guard_core as gc, notify_mobile as nm
cfg = gc.load_config()['notifications']['chatgpt_gmail_trigger']
pw = nm.get_gmail_app_password()
with imaplib.IMAP4_SSL('imap.gmail.com', 993, timeout=15) as m:
    m.login(cfg['gmail_address'], pw)
    print('IMAP LOGIN OK')
"

Write-Host "2) 테스트 알림 메일 발송 중..." -ForegroundColor Cyan
& $pythonExe -X utf8 (Join-Path $baseDir "notify_mobile.py") --test --project "QuotaGuard-테스트" --cwd $baseDir --remaining 8.0 --used 92.0 --weekly-used 50.0
