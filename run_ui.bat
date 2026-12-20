@echo off
setlocal
title Kokoro Voiceover Studio
cd /d "%~dp0"

if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" "webui\server.py" %*
) else (
  echo Could not find .venv\Scripts\python.exe
  echo Run this project from the folder that contains its .venv, or install Kokoro first.
  pause
  exit /b 1
)

if errorlevel 1 pause
