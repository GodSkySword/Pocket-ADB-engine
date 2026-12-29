#!/data/data/com.termux/files/usr/bin/bash
PAGE="${1:-apps}"
URL="http://127.0.0.1:8765/${PAGE}"

if ! curl -sf --max-time 1 "http://127.0.0.1:8765/api/health" >/dev/null 2>&1; then
  termux-wake-lock >/dev/null 2>&1
  nohup python3 "$HOME/pocket-ai/server.py" </dev/null > "$HOME/pocket-ai/server.log" 2>&1 &
  for _ in $(seq 1 30); do
    if curl -sf --max-time 1 "http://127.0.0.1:8765/api/health" >/dev/null 2>&1; then
      break
    fi
    sleep 0.2
  done
fi

if ! curl -sf --max-time 1 "http://127.0.0.1:8765/api/health" >/dev/null 2>&1; then
  echo "[X] Local server start nahi hua! Log:"
  cat "$HOME/pocket-ai/server.log" 2>/dev/null
  read -p "Band karne ke liye Enter dabayein..."
  exit 1
fi

termux-open-url "$URL" 2>/dev/null || am start -a android.intent.action.VIEW -d "$URL" >/dev/null 2>&1
