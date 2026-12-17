@echo off
rem Runs the collector forever (restarts 30 s after any crash). Simulation only.
cd /d "%~dp0.."
set RAILWAY_ENVIRONMENT=local
set PYTHONPATH=%CD%
:loop
.venv\Scripts\python.exe run.py >> collector.log 2>&1
timeout /t 30 /nobreak >nul
goto loop
