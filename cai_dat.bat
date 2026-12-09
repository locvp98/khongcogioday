@echo off
setlocal EnableExtensions DisableDelayedExpansion
pushd "%~dp0" || exit /b 1

set "VENV=%LOCALAPPDATA%\MuseMediaSharedRuntime\venv"
set "APP_PY=%VENV%\Scripts\python.exe"
set "PY_CHECK=import sys, tkinter; sys.exit(sys.version_info < (3, 10))"

if exist "%APP_PY%" (
    "%APP_PY%" -c "%PY_CHECK%" >nul 2>&1 && goto install
)

where py.exe >nul 2>&1
if not errorlevel 1 (
    py -3 -c "%PY_CHECK%" >nul 2>&1 && goto create_with_py
)
where python.exe >nul 2>&1
if not errorlevel 1 (
    python -c "%PY_CHECK%" >nul 2>&1 && goto create_with_python
)
echo Can cai Python 3.10 tro len kem Tcl/Tk tu https://www.python.org/downloads/windows/
echo Khi cai, chon "Add python.exe to PATH". Sau do mo lai mo_phan_mem.bat.
goto failed

:create_with_py
py -3 -m venv "%VENV%" || goto failed
goto install

:create_with_python
python -m venv "%VENV%" || goto failed

:install
"%APP_PY%" -m pip install --disable-pip-version-check -r requirements.txt || goto failed

"%APP_PY%" -m playwright install chromium || goto failed

:done
echo Cai dat xong. Mo phan mem bang mo_phan_mem.bat.
popd
if /i not "%~1"=="--no-pause" pause
exit /b 0

:failed
echo Cai dat chua hoan tat. Xem thong bao loi o tren.
popd
if /i not "%~1"=="--no-pause" pause
exit /b 1
