@echo off
setlocal EnableDelayedExpansion
title Formics
cd /d "%~dp0Formics"
echo Formics
echo.
if exist ".venv\Scripts\python.exe" goto ready
echo First run: setting up Formics in this folder. This takes a few minutes.
echo.
set "PY="
if not defined FORMICS_PRIVATE_PYTHON (
  for %%V in (3.12 3.13 3.14) do (
    if not defined PY (
      py -%%V -c "import sys" >nul 2>&1 && set "PY=py -%%V"
    )
  )
)
if defined PY goto havepython
rem No usable Python: fetch a private Python 3.12 into this folder with uv (downloaded privately if needed).
set "UV=uv"
where uv >nul 2>&1
if errorlevel 1 set "UV=%CD%\.uv\uv.exe"
if not "%UV%"=="uv" if not exist "%UV%" (
  echo No Python found. Downloading the uv tool from astral.sh into Formics\.uv - PATH is not changed...
  powershell -NoProfile -ExecutionPolicy Bypass -Command "$env:UV_INSTALL_DIR='%CD%\.uv'; $env:UV_NO_MODIFY_PATH='1'; irm https://astral.sh/uv/install.ps1 | iex"
  if not exist "%UV%" goto nopython
)
echo Fetching a private Python 3.12 into Formics\.python...
set "UV_PYTHON_INSTALL_DIR=%CD%\.python"
"%UV%" python install 3.12 || goto nopython
for /f "delims=" %%P in ('"%UV%" python find 3.12 2^>nul') do set "PY="%%P""
:havepython
if not defined PY goto nopython
echo Using !PY!
!PY! setup_hads.py || goto failed
:ready
if defined FORMICS_NO_MONITOR (
  ".venv\Scripts\python.exe" -I -B formics.py start --no-monitor || goto failed
) else (
  ".venv\Scripts\python.exe" -I -B formics.py start || goto failed
)
echo.
echo Use the Formics project picker to open a project, create one, or link an existing folder.
echo Then open the project folder shown above in Claude Code or Codex.
rem Close on success. The monitor opens on its own for the chosen project. The window stays open only when something failed.
timeout /t 5 /nobreak >nul 2>&1
exit /b 0
:nopython
echo.
echo Formics could not find or download Python. Check the internet connection, or install Python 3.12-3.14
echo from https://www.python.org/downloads/ and run Start Formics.cmd again.
pause
exit /b 1
:failed
echo.
echo Formics setup stopped. The message above says why. It also needs Git (https://git-scm.com).
pause
exit /b 1
