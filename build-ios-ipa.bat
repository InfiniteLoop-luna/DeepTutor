@echo off
setlocal
chcp 65001 >nul
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0build-ios-ipa.ps1" %*
set "rc=%errorlevel%"
if "%~1"=="" pause
exit /b %rc%
