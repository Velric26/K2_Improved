@echo off
setlocal
set "PYTHON=%ProgramFiles%\OrcaSlicer\python\python.exe"
if not exist "%PYTHON%" set "PYTHON=python"
"%PYTHON%" "%~dp0install_plugin.py" %*
set "RESULT=%errorlevel%"
pause
exit /b %RESULT%
