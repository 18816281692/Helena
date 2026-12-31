@echo off
setlocal DisableDelayedExpansion
set "DL_DIR=E:\DrugLab_051"
if not exist "%DL_DIR%\app\runtime\python.exe" (
 echo DrugLab runtime not found at %DL_DIR%\app\runtime\python.exe
 pause
 exit /b 1
)
"%DL_DIR%\app\runtime\python.exe" -B -X utf8 "%~dp0install_poseqc.py"
pause
