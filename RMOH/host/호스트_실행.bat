@echo off
chcp 65001 >nul
rem 관리자 권한이 아니면 스스로 관리자 권한으로 다시 실행 (관리자 창 조작용)
net session >nul 2>&1
if %errorlevel% neq 0 (
  powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
  exit /b
)
cd /d "%~dp0"
where py >nul 2>nul
if %errorlevel%==0 (
  py host_agent.py
) else (
  python host_agent.py
)
pause
