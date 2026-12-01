@echo off
rem 1,000 simulated futures climbing the stakes ladder (tournaments and cash), drawn in R. Opens the report.
cd /d "%~dp0"
python tools\ladder_sims.py %*
if errorlevel 1 (
  echo.
  echo Something went wrong - copy the message above and send it to Claude.
  pause
)
