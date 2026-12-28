@echo off
rem Polydex PPS - run the setup from a cloned repository.
rem Needs Python 3 on PATH. For the no-Python path, download the release .exe instead.
setlocal
python "%~dp0PolydexProSetup.py" %*
exit /b %errorlevel%
