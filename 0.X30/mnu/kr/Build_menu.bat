@echo off
setlocal DisableDelayedExpansion
chcp 65001 >nul
set "MODE="
if "%~1"=="" set "MODE=--menu"
python -X utf8 -B "%~dp0..\..\..\tools\x30\build_menu.py" %MODE% %*
set "BUILD_RESULT=%ERRORLEVEL%"
if not defined XS3_NO_PAUSE pause
exit /b %BUILD_RESULT%
