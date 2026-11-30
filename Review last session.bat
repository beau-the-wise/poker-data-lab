@echo off
rem Imports new cash-game hands from ACR / HM3Archive and opens a review of your latest session.
cd /d "%~dp0"
python tools\session_review.py %*
if errorlevel 1 (
  echo.
  echo Something went wrong - copy the message above and send it to Claude.
  pause
)
