@echo off
chcp 65001 >nul
cd /d "%~dp0"
rem Code root stays here so the timeout fixes under gui\ are used.
set "TCR_PMHC_ROOT=%~dp0"
rem This launcher lives at the repository root, which IS the data root
rem (full DB + CSV under data\). Resolve to this directory, pure ASCII.
for %%D in ("%~dp0.") do set "TCR_PMHC_DATA_ROOT=%%~fD"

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
echo [Starting] Loading DB and model. A green "loading" card will appear first;
echo           the main window usually shows within 10-20 seconds.
echo [Note]    If another workbench is already open, this window will simply
echo           bring that one to the front and close (no duplicate instance).
echo [Keys]    Enter=send  Shift+Enter=newline  Esc=stop  Ctrl+N=new chat.
echo Keep this console open while using the workbench.
echo Close the desktop window (or this console) to stop the app.
echo ============================================================
echo.

"%PY%" "tcr_pmhc_desktop_v3.py"

echo.
echo Workbench stopped (exit code %ERRORLEVEL%).
pause
