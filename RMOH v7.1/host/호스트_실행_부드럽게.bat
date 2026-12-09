@echo off
rem Re-run as administrator if not already (needed to control admin windows)
net session >nul 2>&1
if %errorlevel% neq 0 (
  powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
  exit /b
)
cd /d "%~dp0"
where py >nul 2>nul
if %errorlevel%==0 (
  py host_agent.py --smooth
) else (
  python host_agent.py --smooth
)
pause
