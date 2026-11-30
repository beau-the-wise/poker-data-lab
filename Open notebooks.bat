@echo off
rem Opens Jupyter on the notebooks folder (first look, then vs now, pocket nines).
cd /d "%~dp0"
python -m jupyter notebook notebooks
if errorlevel 1 pause
