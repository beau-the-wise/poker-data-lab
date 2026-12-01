@echo off
rem Logs a live session (asks one question at a time), then opens the live review.
rem To just open the review:  Log live session.bat report
cd /d "%~dp0"
if "%~1"=="" (
  python tools\live_log.py add
) else (
  python tools\live_log.py %*
)
if errorlevel 1 (
  echo.
  echo Something went wrong - copy the message above and send it to Claude.
  pause
)
