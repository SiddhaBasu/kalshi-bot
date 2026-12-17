# One-paste setup for the KXBTC15M collector on Windows (PowerShell, no admin needed).
# Installs Git + Python 3.12 if missing, clones the repo, installs dependencies, starts the
# backend, and registers it to start at every log-on. Simulation only: no API keys, no real orders.
$ErrorActionPreference = "Stop"
$repo   = "https://github.com/SiddhaBasu/kalshi-bot.git"
$branch = "feature/btc-15m-market-module-kul1rk"
$dir    = if ($env:KALSHI_COLLECTOR_DIR) { $env:KALSHI_COLLECTOR_DIR } else { Join-Path $HOME "kalshi-collector" }
# OneDrive-synced folders corrupt/lock SQLite files and choke on .git and .venv: refuse them.
if ($dir -match "OneDrive") { Write-Host "Pick a folder OUTSIDE OneDrive (e.g. $HOME\kalshi-collector)." -ForegroundColor Red; exit 1 }

function Need($name, $test, $wingetId) {
  if (& $test) { return }
  Write-Host "Installing $name ..."
  winget install --id $wingetId -e --silent --accept-package-agreements --accept-source-agreements
  Write-Host "`n$name was installed. CLOSE this window, open a NEW PowerShell, and paste the script again." -ForegroundColor Yellow
  exit 0
}
Need "Git"        { Get-Command git -ErrorAction SilentlyContinue }              "Git.Git"
Need "Python 3.12" { try { py -3.12 --version 2>$null | Out-Null; $LASTEXITCODE -eq 0 } catch { $false } } "Python.Python.3.12"

if (Test-Path $dir) { git -C $dir fetch origin $branch; git -C $dir checkout $branch; git -C $dir pull origin $branch }
else                { git clone -b $branch $repo $dir }
Set-Location $dir

if (-not (Test-Path ".venv")) { py -3.12 -m venv .venv }
& .\.venv\Scripts\python.exe -m pip install --quiet --upgrade pip
& .\.venv\Scripts\python.exe -m pip install --quiet -r requirements.txt

# Start-at-log-on task. RAILWAY_ENVIRONMENT=local only turns off run.py's auto-reload.
$cmd = "/c cd /d `"$dir`" && set RAILWAY_ENVIRONMENT=local&& set PYTHONPATH=$dir&& .venv\Scripts\python.exe run.py >> collector.log 2>&1"
$action  = New-ScheduledTaskAction -Execute "cmd.exe" -Argument $cmd
$trigger = New-ScheduledTaskTrigger -AtLogOn
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -RestartCount 99 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit ([TimeSpan]::Zero)
Register-ScheduledTask -TaskName "KalshiCollector" -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null

# Keep the PC awake while plugged in (sleeping creates gaps in the 1 Hz data).
powercfg /change standby-timeout-ac 0
powercfg /change hibernate-timeout-ac 0

Start-ScheduledTask -TaskName "KalshiCollector"
Write-Host "Starting the collector ..."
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
