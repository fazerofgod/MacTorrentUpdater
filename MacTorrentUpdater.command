#!/bin/bash
# MacTorrentUpdater.command : lance run.sh dans un Terminal minimisé puis fermé.
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "$0")" && pwd)"
LOG_FILE="$PROJECT_DIR/data/logs/launcher.log"

mkdir -p "$PROJECT_DIR/data/logs"

osascript <<EOF
tell application "Terminal"
    do script "cd \"$PROJECT_DIR\"; ./run.sh >> \"$LOG_FILE\" 2>&1; exit"
    set miniaturized of front window to true
    delay 0.2
    close front window saving no
end tell
EOF
