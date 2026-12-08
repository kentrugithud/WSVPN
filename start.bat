@echo off
cd /d "%~dp0"
set PYW=
pyw --version >nul 2>&1
if not errorlevel 1 set PYW=pyw
if defined PYW goto run
set PYW=pythonw
:run
start "" %PYW% "%~dp0wsvpn.py"
