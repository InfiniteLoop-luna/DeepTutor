@echo off
setlocal
chcp 65001 >nul
pushd "%~dp0apps\mobile" || exit /b 1
if not exist "node_modules\qrcode\package.json" goto install
if not exist "node_modules\jsqr\package.json" goto install
if not exist "node_modules\.bin\tsx.cmd" goto install
goto run
:install
call npm.cmd ci --no-audit --no-fund
if errorlevel 1 goto done
:run
call npm.cmd run sync:bank -- %*
:done
set "rc=%errorlevel%"
popd
if "%~1"=="" pause
exit /b %rc%
