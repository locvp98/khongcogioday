@echo off
setlocal EnableExtensions DisableDelayedExpansion
pushd "%~dp0" || exit /b 1

set "APP_PY=%LOCALAPPDATA%\MuseMediaSharedRuntime\venv\Scripts\python.exe"
if exist "%APP_PY%" (
    "%APP_PY%" -c "import sys, tkinter, PIL.ImageTk, tkinterdnd2, imageio_ffmpeg, certifi; from pathlib import Path; from playwright.sync_api import sync_playwright; p=sync_playwright().start(); ok=Path(p.chromium.executable_path).is_file(); p.stop(); sys.exit(sys.version_info < (3, 10) or not ok)" >nul 2>&1 && goto launch
)
call "%~dp0cai_dat.bat" --no-pause || goto failed

:launch
"%APP_PY%" main.py || goto failed
popd
exit /b 0

:failed
echo Khong mo duoc Muse Video Parallel Studio. Xem thong bao loi o tren.
popd
pause
exit /b 1
