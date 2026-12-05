@echo off
chcp 65001 >nul
cd /d "%~dp0"
rem Three-column session layout prototype (v3). Original desktop file untouched.
set "TCR_PMHC_ROOT=%~dp0"
rem Data root is two levels up: source checkout with full DB + CSV.
for %%D in ("%~dp0..\..") do set "TCR_PMHC_DATA_ROOT=%%~fD"

set "PY=D:/anaconda3/python.exe"
if not exist "%PY%" set "PY=%USERPROFILE%\anaconda3\python.exe"
if not exist "%PY%" set "PY=python"

echo ============================================================
echo  TCR-pMHC Workbench - three-column session layout (v3)
echo ============================================================
echo Python : %PY%
echo Code   : %TCR_PMHC_ROOT%
echo Data   : %TCR_PMHC_DATA_ROOT%
echo.
echo Saved API key, model and all 11 function pages are preserved.
echo ============================================================
echo.

"%PY%" "tcr_pmhc_desktop_v3.py"

echo.
echo Workbench stopped.
pause
