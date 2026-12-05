@echo off
chcp 65001 >nul
cd /d "%~dp0"
rem Code root stays here so the timeout fixes under gui\ are used.
set "TCR_PMHC_ROOT=%~dp0"
rem Data root is two levels up: the source checkout with the full DB + CSV.
rem Derived as a path so this .bat stays pure ASCII (no CJK encoding issues).
for %%D in ("%~dp0..\..") do set "TCR_PMHC_DATA_ROOT=%%~fD"

rem Python that has PyQt5 / pandas / openai installed.
rem Edit the PY= line if your Python lives elsewhere.
set "PY=D:\anaconda3\python.exe"
if not exist "%PY%" set "PY=%USERPROFILE%\anaconda3\python.exe"
if not exist "%PY%" set "PY=python"

rem Unified entry: both launchers now open the mainstream (v3) chat UI.
rem The legacy two-column file tcr_pmhc_desktop.py is kept only as an archive;
rem it is a functional subset and is no longer maintained as a separate UI.
echo ============================================================
echo  TCR-pMHC Workbench  -  desktop app (mainstream chat UI, v3)
echo ============================================================
echo Python : %PY%
echo Code   : %TCR_PMHC_ROOT%
echo Data   : %TCR_PMHC_DATA_ROOT%
echo.
echo The native desktop window will open shortly.
echo Saved API key, model and settings are loaded automatically.
echo Enter=send  Shift+Enter=newline  Esc=stop  Ctrl+N=new chat.
echo Keep this window open while using the workbench.
echo Close the desktop window (or this console) to stop the app.
echo ============================================================
echo.

"%PY%" "tcr_pmhc_desktop_v3.py"

echo.
echo Workbench stopped.
pause
