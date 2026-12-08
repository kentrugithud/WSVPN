@echo off
cd /d "%~dp0"
set PYCMD=
for %%V in (3.13 3.12 3.11 3.10 3.9) do if not defined PYCMD py -%%V --version >nul 2>&1 && set PYCMD=py -%%V
if defined PYCMD goto have_python
py --version >nul 2>&1
if not errorlevel 1 set PYCMD=py
if defined PYCMD goto have_python
python --version >nul 2>&1
if not errorlevel 1 set PYCMD=python
if defined PYCMD goto have_python
echo.
echo Python was not found. Install 64-bit Python 3.12 or 3.13 from python.org (tick Add Python to PATH).
echo.
pause
exit /b 1

:have_python
echo Using: %PYCMD%
echo [1/2] Installing Python libraries...
%PYCMD% -m pip install -r requirements.txt
if errorlevel 1 goto fail
echo.
echo [2/2] Downloading tun2socks.exe and wintun.dll...
%PYCMD% build.py --deps
if errorlevel 1 goto fail
echo.
echo Done. Now run start.bat
echo.
pause
exit /b 0

:fail
echo.
echo Failed. Read the message above.
pause
exit /b 1
