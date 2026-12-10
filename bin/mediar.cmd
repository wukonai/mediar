@echo off
rem mediar CLI (scripts\mediar.py): mediar auth login | mediar mcp | mediar doctor
rem Python: MEDIAR_PYTHON, then the managed one (MEDIAR_HOME\runtime\python\<current.txt>\python.exe), then py -3.12
setlocal
set "MEDIAR_PY=%MEDIAR_PYTHON%"
if not defined MEDIAR_PY call :managed
if defined MEDIAR_PY (
  "%MEDIAR_PY%" -B -X utf8 -I "%~dp0..\scripts\mediar.py" %*
) else (
  py -3.12 -B -X utf8 -I "%~dp0..\scripts\mediar.py" %*
)
exit /b %ERRORLEVEL%

:managed
set "MEDIAR_RT=%MEDIAR_HOME%"
if not defined MEDIAR_RT set "MEDIAR_RT=%USERPROFILE%\.mediar"
set "MEDIAR_RT=%MEDIAR_RT%\runtime\python"
if not exist "%MEDIAR_RT%\current.txt" exit /b 0
set "MEDIAR_VER="
set /p MEDIAR_VER=<"%MEDIAR_RT%\current.txt"
if not defined MEDIAR_VER exit /b 0
if exist "%MEDIAR_RT%\%MEDIAR_VER%\python.exe" set "MEDIAR_PY=%MEDIAR_RT%\%MEDIAR_VER%\python.exe"
exit /b 0
