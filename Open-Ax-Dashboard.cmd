@echo off
setlocal
set "DASH_PY=%~dp0.venv\Scripts\python.exe"
set "DASH_WORKSPACE=%~dp0runs\sto-ax"
if not "%~1"=="" set "DASH_WORKSPACE=%~f1"
if not exist "%DASH_PY%" (
  echo Python was not found at "%DASH_PY%".
  echo Follow the README installation steps first.
  pause
  exit /b 1
)
echo Opening the Ax trial dashboard. Keep this window open while using it.
"%DASH_PY%" -B -m sto_ax_bo.dashboard --workspace "%DASH_WORKSPACE%" --open
if errorlevel 1 pause
