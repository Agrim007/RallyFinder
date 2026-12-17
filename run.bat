@echo off
setlocal
cd /d "%~dp0"

where ffmpeg >nul 2>nul || (
  echo [!] ffmpeg not found on PATH. Install it with:  winget install Gyan.FFmpeg
  echo     then open a NEW terminal and run this again.
  pause & exit /b 1
)

if not exist .venv (
  echo Creating virtual environment...
  py -3 -m venv .venv || python -m venv .venv || (echo [!] Python 3.10+ required & pause & exit /b 1)
  .venv\Scripts\python -m pip install --upgrade pip
)
rem installs anything new in requirements.txt (fast when nothing changed)
.venv\Scripts\python -m pip install -q -r requirements.txt || (pause & exit /b 1)

start "" http://127.0.0.1:8000
.venv\Scripts\python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
