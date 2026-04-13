@echo off
setlocal
cd /d "%~dp0"
if exist config.json del /f /q config.json
echo 已清理本地 config.json
pause
