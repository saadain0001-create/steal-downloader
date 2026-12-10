#!/bin/sh
# Render free plan has 512 MB, so keep everything lean.
PORT="${PORT:-10000}"
# Render secret files are read-only; yt-dlp rewrites its cookie file, so use a writable copy.
if [ -f /etc/secrets/cookies.txt ]; then cp /etc/secrets/cookies.txt ./cookies.txt; echo "cookies: loaded"; else echo "cookies: none"; fi
pip install -q --user -U "yt-dlp[default]" || true
exec waitress-serve --listen=0.0.0.0:"$PORT" --threads=4 --channel-timeout=600 app:app
