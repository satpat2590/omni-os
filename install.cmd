@echo off
python "%~dp0scripts\local.py" %*
if errorlevel 1 exit /b %ERRORLEVEL%
