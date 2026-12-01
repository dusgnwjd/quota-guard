param(
    [Parameter(Mandatory=$true)][string]$Tool,
    [Parameter(Mandatory=$true)][string]$SessionId,
    [string]$ProjectName = "현재 작업",
    [Parameter(Mandatory=$true)][double]$RemainingPercent,
    [Parameter(Mandatory=$true)][double]$UsedPercent,
    [Parameter(Mandatory=$true)][long]$ResetsAt,
    [int]$BufferSeconds = 60,
    [string]$Cwd = "",
    [string]$WeeklyUsedPercent = "",
    [Parameter(Mandatory=$true)][string]$PythonExe,
    [Parameter(Mandatory=$true)][string]$BaseDir
)

$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName PresentationFramework, PresentationCore, WindowsBase

$guardCore = Join-Path $BaseDir "guard_core.py"
$resumeCodex = Join-Path $BaseDir "resume_codex.py"
$resumeClaude = Join-Path $BaseDir "resume_claude.py"

$resetLocal = [DateTimeOffset]::FromUnixTimeSeconds($ResetsAt).ToLocalTime()
$resumeLocal = [DateTimeOffset]::FromUnixTimeSeconds($ResetsAt + $BufferSeconds).ToLocalTime()
$resetStr = $resetLocal.ToString("yyyy-MM-dd HH:mm:ss")
$resumeHm = $resumeLocal.ToString("HH:mm:ss")
$toolTitle = switch ($Tool) {
    "codex" { "Codex" }
    "claude" { "Claude Code" }
    default { "Antigravity" }
}

$weeklyText = ""
if ($WeeklyUsedPercent -ne "") {
    $weeklyText = "주간 한도 사용률: $WeeklyUsedPercent%"
    try {
        if ([double]$WeeklyUsedPercent -ge 90.0) {
            $weeklyText += "  (주의: 주간 한도도 임박!)"
        }
    } catch {}
}

$xaml = @"
<Window xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
        xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
        Title="$toolTitle 5시간 한도 승인"
        Width="490" SizeToContent="Height"
        WindowStartupLocation="CenterScreen"
        ResizeMode="NoResize"
        Topmost="True"
        Background="#1E1E24" Foreground="#F3F4F6"
        FontFamily="Malgun Gothic, Segoe UI">
    <Border Padding="22" BorderBrush="#3B3B47" BorderThickness="1">
        <StackPanel>
            <TextBlock Text="⏸ $toolTitle 5시간 한도 도달 직전" FontSize="18" FontWeight="Bold" Foreground="#FBBF24" Margin="0,0,0,8"/>
            <TextBlock Name="SummaryText" FontSize="13.5" Foreground="#E5E7EB" TextWrapping="Wrap" Margin="0,0,0,10"/>

            <Border Background="#2A2A34" CornerRadius="6" Padding="12" Margin="0,0,0,14">
                <StackPanel>
                    <Grid Margin="0,0,0,6">
                        <TextBlock Text="5시간 한도 사용률" FontSize="12" Foreground="#9CA3AF"/>
                        <TextBlock Name="PctLabel" FontSize="12" FontWeight="Bold" Foreground="#F87171" HorizontalAlignment="Right"/>
                    </Grid>
                    <ProgressBar Name="UsageBar" Height="10" Minimum="0" Maximum="100" Foreground="#EF4444" Background="#3F3F4E" BorderThickness="0"/>
                    <TextBlock Name="ResetInfo" FontSize="12.5" Foreground="#D1D5DB" Margin="0,10,0,0"/>
                    <TextBlock Name="CountdownText" FontSize="12.5" FontWeight="SemiBold" Foreground="#60A5FA" Margin="0,2,0,0"/>
                    <TextBlock Name="WeeklyInfo" FontSize="12" Foreground="#FCD34D" Margin="0,4,0,0"/>
                </StackPanel>
            </Border>

            <Button Name="BtnSchedule" Height="42" Margin="0,0,0,8"
                    Background="#2563EB" Foreground="White" FontSize="13.5" FontWeight="SemiBold"
                    BorderThickness="0" Cursor="Hand"/>

            <Button Name="BtnContinue" Height="40" Margin="0,0,0,8"
                    Background="#D97706" Foreground="White" FontSize="13" FontWeight="SemiBold"
                    BorderThickness="0" Cursor="Hand"
                    Content="지금 계속 진행 (이번 5시간 창 재알림 없음)"/>

            <Button Name="BtnPause" Height="34"
                    Background="#374151" Foreground="#E5E7EB" FontSize="12.5"
                    BorderThickness="0" Cursor="Hand"
                    Content="일단 중지 유지"/>

            <TextBlock Name="StatusText" FontSize="12" Foreground="#34D399" Margin="0,10,0,0" TextWrapping="Wrap" Visibility="Collapsed"/>
        </StackPanel>
    </Border>
</Window>
"@

try {
    $reader = New-Object System.Xml.XmlNodeReader ([xml]$xaml)
    $window = [Windows.Markup.XamlReader]::Load($reader)

    $summaryText = $window.FindName("SummaryText")
    $pctLabel = $window.FindName("PctLabel")
    $usageBar = $window.FindName("UsageBar")
    $resetInfo = $window.FindName("ResetInfo")
    $countdownText = $window.FindName("CountdownText")
    $weeklyInfo = $window.FindName("WeeklyInfo")
    $btnSchedule = $window.FindName("BtnSchedule")
    $btnContinue = $window.FindName("BtnContinue")
    $btnPause = $window.FindName("BtnPause")
    $statusText = $window.FindName("StatusText")

    $summaryText.Text = "[$ProjectName] 프로젝트 진행 중 5시간 사용량 한도가 잔여 $([math]::Round($RemainingPercent, 1))% 이하로 떨어져 작업을 일시 중지했습니다. 다음 리셋 직후 자동으로 재개할지, 지금 계속할지 선택하세요."
    $pctLabel.Text = "사용 $([math]::Round($UsedPercent, 1))% / 잔여 $([math]::Round($RemainingPercent, 1))%"
    $usageBar.Value = [math]::Min(100, [math]::Max(0, $UsedPercent))
    $resetInfo.Text = "다음 리셋 시각: $resetStr"
    $btnSchedule.Content = "다음 리셋 직후($resumeHm) 자동 재개 (추천)"
    if ($weeklyText -ne "") {
        $weeklyInfo.Text = $weeklyText
    } else {
        $weeklyInfo.Visibility = "Collapsed"
    }

    $updateCountdown = {
        $nowUnix = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds()
        $rem = [math]::Max(0, $ResetsAt - $nowUnix)
        $ts = [TimeSpan]::FromSeconds($rem)
        if ($rem -le 0) {
            $countdownText.Text = "리셋 시각에 도달했습니다! 지금 바로 재개할 수 있습니다."
        } elseif ($ts.Hours -gt 0) {
            $countdownText.Text = "리셋까지 남은 시간: $($ts.Hours)시간 $($ts.Minutes)분 $($ts.Seconds)초"
        } else {
            $countdownText.Text = "리셋까지 남은 시간: $($ts.Minutes)분 $($ts.Seconds)초"
        }
    }
    & $updateCountdown

    $timer = New-Object System.Windows.Threading.DispatcherTimer
    $timer.Interval = [TimeSpan]::FromSeconds(1)
    $timer.Add_Tick($updateCountdown)
    $timer.Start()

    $btnSchedule.Add_Click({
        $btnSchedule.IsEnabled = $false
        $btnContinue.IsEnabled = $false
        $btnPause.IsEnabled = $false
        $statusText.Visibility = "Visible"
        $statusText.Text = "Windows 작업 스케줄러에 자동 재개를 등록하는 중..."
        $schedCmd = if ($Tool -eq "claude") { "schedule-claude" } else { "schedule-codex" }
        $out = & $PythonExe -X utf8 $guardCore $schedCmd --session-id $SessionId --resets-at $ResetsAt --cwd $Cwd 2>&1
        if ($LASTEXITCODE -eq 0) {
            $statusText.Text = "✅ $resumeHm 자동 재개 예약 완료! 이 창은 곧 닫힙니다."
            Start-Sleep -Milliseconds 1100
            $window.Close()
        } else {
            $statusText.Foreground = "#F87171"
            $statusText.Text = "⚠️ 예약 등록 실패: $out"
            $btnSchedule.IsEnabled = $true
            $btnContinue.IsEnabled = $true
            $btnPause.IsEnabled = $true
        }
    })

    $btnContinue.Add_Click({
        $btnSchedule.IsEnabled = $false
        $btnContinue.IsEnabled = $false
        $btnPause.IsEnabled = $false
        $statusText.Visibility = "Visible"
        $statusText.Text = "이번 5시간 창 예외 승인 및 작업 재개 중..."
        & $PythonExe -X utf8 $guardCore approve --tool $Tool --reset-key "$ResetsAt" --note "dialog-1click" | Out-Null
        $pywExe = Join-Path (Split-Path -Parent $PythonExe) "pythonw.exe"
        if (-not (Test-Path $pywExe)) { $pywExe = $PythonExe }
        if ($Tool -eq "codex") {
            Start-Process -FilePath $pywExe -ArgumentList @("-X", "utf8", $resumeCodex, "--session-id", $SessionId, "--cwd", $Cwd, "--mode", "continue") -WindowStyle Hidden
        } elseif ($Tool -eq "claude") {
            Start-Process -FilePath $pywExe -ArgumentList @("-X", "utf8", $resumeClaude, "--session-id", $SessionId, "--cwd", $Cwd, "--mode", "continue") -WindowStyle Hidden
        }
        $statusText.Text = "✅ 승인 완료! 작업을 재개합니다."
        Start-Sleep -Milliseconds 800
        $window.Close()
    })

    $btnPause.Add_Click({
        $window.Close()
    })

    $window.Add_Closed({
        $timer.Stop()
    })

    [void]$window.ShowDialog()
} finally {
    try {
        & $PythonExe -X utf8 $guardCore clear-dialog --tool $Tool --session-id $SessionId --reset-key "$ResetsAt" | Out-Null
    } catch {}
}
