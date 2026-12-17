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

    Write-Host "[1/6] Getting the code ..."
    if (Test-Path (Join-Path $dir ".git")) {
      Run git -C $dir fetch origin $branch
      Run git -C $dir checkout $branch
      Run git -C $dir pull origin $branch
    } else {
      Run git clone -b $branch $repo $dir
    }
    Set-Location $dir -ErrorAction Stop
    Write-Host "[2/6] Code ready in $dir"

    Write-Host "[3/6] Python environment ..."
    if (-not (Test-Path ".venv")) { Run py -3.12 -m venv .venv }
    Write-Host "[4/6] Installing dependencies (a few minutes the first time) ..."
    Run .\.venv\Scripts\python.exe -m pip install --quiet --upgrade pip
    Run .\.venv\Scripts\python.exe -m pip install --quiet -r requirements.txt

    # Start at every log-on with NO admin rights: a hidden launcher in the user's Startup folder.
    $runner  = Join-Path $dir "scripts\run-collector.cmd"
    $startup = [Environment]::GetFolderPath("Startup")
    $vbs     = Join-Path $startup "KalshiCollector.vbs"
    Set-Content -Path $vbs -Encoding ASCII -Value ('CreateObject("Wscript.Shell").Run """' + $runner + '""", 0, False')
    Write-Host "[5/6] Startup launcher installed: $vbs"

    # Keep the PC awake while plugged in (sleeping creates gaps in the 1 Hz data).
    powercfg /change standby-timeout-ac 0
    powercfg /change hibernate-timeout-ac 0

    Write-Host "[6/6] Starting the collector now ..."
    Start-Process -FilePath "wscript.exe" -ArgumentList "`"$vbs`""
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
