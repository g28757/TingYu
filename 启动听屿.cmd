@echo off
setlocal
set "appdir=%ProgramFiles%\TingYu"
if not exist "%appdir%\app.py" set "appdir=%~dp0work\dist"
start "" "%appdir%\runtime\pythonw.exe" -I -B "%appdir%\app.py"
