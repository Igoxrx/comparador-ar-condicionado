@echo off
cd /d "%~dp0"
python comparador.py
if errorlevel 1 pause
