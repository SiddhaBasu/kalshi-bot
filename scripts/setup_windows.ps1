# One-paste setup for the KXBTC15M collector on Windows PowerShell (no admin needed).
# Wrapped in & { } so pasting runs it as ONE unit (line-by-line paste splits if/else and keeps going after errors).
# Simulation only: no API keys, no real orders.
& {
  $repo   = "https://github.com/SiddhaBasu/kalshi-bot.git"
  $branch = "feature/btc-15m-market-module-kul1rk"
  $dir    = if ($env:KALSHI_COLLECTOR_DIR) { $env:KALSHI_COLLECTOR_DIR } else { Join-Path $HOME "kalshi-collector" }

  # Native tools (git/pip) print progress to stderr, so judge them by exit code, not by stderr text.
  function Run { param([string]$exe) $a = $args; & $exe @a; if ($LASTEXITCODE -ne 0) { throw "Command failed ($LASTEXITCODE): $exe $a" } }

  # Returns $true if already installed; otherwise installs it and returns $false (needs a fresh window).
  function Need { param($name, $test, $wingetId)
    if (& $test) { return $true }
    Write-Host "Installing $name ..."
    winget install --id $wingetId -e --silent --accept-package-agreements --accept-source-agreements
    Write-Host "`n$name was installed. CLOSE this window, open a NEW PowerShell, and paste the script again." -ForegroundColor Yellow
    return $false
  }

  try {
    if ($dir -match "OneDrive") { throw "Pick a folder OUTSIDE OneDrive (it corrupts SQLite and chokes on .git/.venv)." }
    if (-not (Need "Git" { [bool](Get-Command git -ErrorAction SilentlyContinue) } "Git.Git")) { return }
    if (-not (Need "Python 3.12" { try { py -3.12 --version 2>$null | Out-Null; $LASTEXITCODE -eq 0 } catch { $false } } "Python.Python.3.12")) { return }

    if (Test-Path (Join-Path $dir ".git")) {
      Run git -C $dir fetch origin $branch
      Run git -C $dir checkout $branch
      Run git -C $dir pull origin $branch
    } else {
      Run git clone -b $branch $repo $dir
    }
    Set-Location $dir -ErrorAction Stop

    if (-not (Test-Path ".venv")) { Run py -3.12 -m venv .venv }
    Run .\.venv\Scripts\python.exe -m pip install --quiet --upgrade pip
    Run .\.venv\Scripts\python.exe -m pip install --quiet -r requirements.txt

    # Start-at-log-on task. RAILWAY_ENVIRONMENT=local only turns off run.py's auto-reload.
    $cmd = "/c cd /d `"$dir`" && set RAILWAY_ENVIRONMENT=local&& set PYTHONPATH=$dir&& .venv\Scripts\python.exe run.py >> collector.log 2>&1"
    $action   = New-ScheduledTaskAction -Execute "cmd.exe" -Argument $cmd
    $trigger  = New-ScheduledTaskTrigger -AtLogOn
    $settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -RestartCount 99 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit ([TimeSpan]::Zero)
    Register-ScheduledTask -TaskName "KalshiCollector" -Action $action -Trigger $trigger -Settings $settings -Force -ErrorAction Stop | Out-Null

    # Keep the PC awake while plugged in (sleeping creates gaps in the 1 Hz data).
    powercfg /change standby-timeout-ac 0
    powercfg /change hibernate-timeout-ac 0

    Start-ScheduledTask -TaskName "KalshiCollector" -ErrorAction Stop
    Write-Host "Starting the collector (first start can take a minute) ..."
    $ok = $false
    for ($i = 0; $i -lt 40; $i++) {
      Start-Sleep -Seconds 3
      try { if ((Invoke-WebRequest -UseBasicParsing http://localhost:8000/api/health -TimeoutSec 3).StatusCode -eq 200) { $ok = $true; break } } catch {}
    }
    if ($ok) { Write-Host "`nCollector is RUNNING. Health check OK." -ForegroundColor Green }
    else     { Write-Host "`nNot responding yet. Check the log: $dir\collector.log" -ForegroundColor Red }
    Write-Host "Folder: $dir   Log: $dir\collector.log   Data: $dir\tradingbot.db"
    Write-Host "If Windows Firewall asks about Python, click Cancel (only localhost is needed)."
    Write-Host "Score it any time:  cd $dir ; `$env:PYTHONPATH='.' ; .\.venv\Scripts\python.exe -m backend.research.score_late_window"
  } catch {
    Write-Host "`nFAILED: $_" -ForegroundColor Red
  }
}
