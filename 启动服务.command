#!/bin/bash
DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$DIR" || exit 1
PORT="$(python3 - <<'PY'
import json
from pathlib import Path
path = Path('config.json')
port = 5678
if path.exists():
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        value = data.get('port', 5678)
        if isinstance(value, int) and 1 <= value <= 65535:
            port = value
    except Exception:
        pass
print(port)
PY
)"
if [ ! -f config.json ]; then
  (sleep 2; open "http://127.0.0.1:${PORT}/settings") &
fi
python3 server.py
