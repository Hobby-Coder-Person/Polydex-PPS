@echo off
rem Polydex PPS - run the setup from a cloned repository.
rem Needs Python 3 (py launcher or python on PATH). The release .exe needs nothing.
setlocal
where py >nul 2>nul
if %errorlevel%==0 (
  py -3 "%~dp0PolydexProSetup.py" %*
  goto :end
)
where python >nul 2>nul
if %errorlevel%==0 (
  python "%~dp0PolydexProSetup.py" %*
  goto :end
)
echo Python 3 was not found on PATH (tried "py -3" and "python").
echo Install it from https://www.python.org/downloads/ - or use the release
echo PolydexProSetup.exe instead, which needs nothing installed.
pause
exit /b 9009
:end
exit /b %errorlevel%
