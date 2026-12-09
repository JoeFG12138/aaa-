@echo off
chcp 65001 >nul
cd /d "%~dp0"
rem Code root stays here so the timeout fixes under gui\ are used.
set "TCR_PMHC_ROOT=%~dp0"
rem This launcher lives at the repository root, which IS the data root
rem (full DB + CSV under data\). Resolve to this directory, pure ASCII.
for %%D in ("%~dp0.") do set "TCR_PMHC_DATA_ROOT=%%~fD"

rem Locate a Python that has PyQt5 / pandas / openai installed.
rem Probe order: env override, local anaconda, user anaconda, py launcher, PATH.
set "PY="
if defined TCR_PMHC_PYTHON if exist "%TCR_PMHC_PYTHON%" set "PY=%TCR_PMHC_PYTHON%"
if not defined PY if exist "D:\anaconda3\python.exe" set "PY=D:\anaconda3\python.exe"
if not defined PY if exist "%USERPROFILE%\anaconda3\python.exe" set "PY=%USERPROFILE%\anaconda3\python.exe"
if not defined PY (
  where py >nul 2>&1
  if not errorlevel 1 (
    for /f "usebackq delims=" %%i in (`py -3 -c "import sys;print(sys.executable)"`) do set "PY=%%i"
  )
)
if not defined PY (
  for /f "usebackq delims=" %%i in (`python -c "import sys;print(sys.executable)"`) do set "PY=%%i"
)
if not defined PY (
  echo ERROR: No Python interpreter found.
  echo Install Anaconda, or set TCR_PMHC_PYTHON to a full python.exe path.
  pause
  exit /b 1
)
"%PY%" -c "import PyQt5,pandas,openai" >nul 2>&1
if errorlevel 1 (
  echo ERROR: %PY% is missing required packages ^(PyQt5 / pandas / openai^).
  echo Install them, or set TCR_PMHC_PYTHON to an interpreter that has them.
  pause
  exit /b 1
)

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
echo [Starting] Loading DB and model; this takes 10-20 seconds on first run.
echo [Note]    No splash window: the app opens behind your current window and
echo           never steals focus. Check the taskbar when it is ready.
echo [Note]    If another workbench is already open, this launcher just exits.
echo [Keys]    Enter=send  Shift+Enter=newline  Esc=stop  Ctrl+N=new chat.
echo Keep this console open while using the workbench.
echo Close the desktop window (or this console) to stop the app.
echo ============================================================
echo.

"%PY%" "tcr_pmhc_desktop_v3.py"

echo.
echo Workbench stopped (exit code %ERRORLEVEL%).
pause
