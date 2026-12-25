@echo off
setlocal
cd /d "%~dp0"
for %%V in (3.12 3.13 3.14) do (
  py -%%V -c "import sys" >nul 2>&1 && (
    py -%%V setup_hads.py || goto failed
    goto done
  )
)
echo Python 3.12, 3.13 or 3.14 was not found. Start Formics.cmd can fetch it for you.
goto failed
:done
echo Setup completed.
pause
exit /b 0
:failed
echo Setup failed. Check messages above and README.md.
pause
exit /b 1
