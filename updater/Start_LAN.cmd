@echo off
setlocal DisableDelayedExpansion
cd /d "%~dp0"
if errorlevel 1 exit /b 1
"app\runtime\python.exe" -B -X utf8 app\server.py --lan
if errorlevel 1 (
 echo DrugLab failed. See the message above.
 pause
 exit /b 1
)
