@echo off
setlocal
cd /d "%~dp0"
set "PORT=5678"
if exist config.json (
    for /f "usebackq delims=" %%i in (`python -c "import json,pathlib; p=pathlib.Path('config.json'); data=json.loads(p.read_text(encoding='utf-8')) if p.exists() else {}; value=str(data.get('port',5678)).strip(); print(value if value.isdigit() and 1^<=int(value)^<=65535 else 5678)" 2^>nul`) do set "PORT=%%i"
)
if not exist config.json (
    start "" powershell -NoProfile -WindowStyle Hidden -Command "Start-Sleep -Seconds 2; Start-Process 'http://127.0.0.1:%PORT%/settings'"
)
python server.py
pause
