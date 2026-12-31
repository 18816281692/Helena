@echo off
setlocal DisableDelayedExpansion
set "DL_DIR=E:\DrugLab_051"
if exist "%~dp0..\DrugLab-0.5.1.txt" set "DL_DIR=%~dp0.."
if exist "%~dp0..\..\DrugLab-0.5.1.txt" set "DL_DIR=%~dp0..\.."
if exist "%~dp0..\DrugLab-0.5.2.txt" set "DL_DIR=%~dp0.."
if exist "%~dp0..\..\DrugLab-0.5.2.txt" set "DL_DIR=%~dp0..\.."
if not exist "%DL_DIR%\app\runtime\python.exe" (
 echo DrugLab installation not found. Extract the patch folder into the installed DrugLab folder.
 pause
 exit /b 1
)
"%DL_DIR%\app\runtime\python.exe" -B -X utf8 "%~dp0update.py" --rollback
if errorlevel 1 (
 pause
 exit /b 1
)
pause
