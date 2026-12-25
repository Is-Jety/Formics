@echo off
setlocal
set "HERE=%~dp0"
if not exist "%HERE%.venv\Scripts\python.exe" (
  echo Formics is not set up yet. Run Setup.cmd first.
  exit /b 1
)
"%HERE%.venv\Scripts\python.exe" -I -B "%HERE%formics.py" %*
