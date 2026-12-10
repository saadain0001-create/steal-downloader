#!/bin/sh
# Render gives the port in $PORT. Fresh yt-dlp on every start, then the token server and the site.
PORT="${PORT:-10000}"
# Render secret files are read-only; yt-dlp rewrites its cookie file, so use a writable copy.
if [ -f /etc/secrets/cookies.txt ]; then cp /etc/secrets/cookies.txt ./cookies.txt; echo "cookies: loaded"; else echo "cookies: none"; fi
pip install -q --user -U "yt-dlp[default]" bgutil-ytdlp-pot-provider || true
(cd /opt/bgutil/server && node build/main.js >/tmp/bgutil.log 2>&1 &)
exec waitress-serve --listen=0.0.0.0:"$PORT" --threads=16 --channel-timeout=600 app:app
