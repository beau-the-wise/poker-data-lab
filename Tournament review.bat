@echo off
rem Imports any new tournament files, then opens the tournament review page.
rem Close ACR first (it flags any running python.exe).
cd /d "%~dp0"
python -m pokerlab tourney "C:\HM3Archive" "C:\ACR Poker"
if errorlevel 1 goto failed
python tools\tourney_review.py %*
if errorlevel 1 goto failed
goto :eof

:failed
echo.
echo Something went wrong - copy the message above and send it to Claude.
pause
