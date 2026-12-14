#!/bin/bash
set -eu

umask 002
mkdir -p -m 700 "$GEOESTATE_BROWSER_PROFILE"
exec 9>"$GEOESTATE_BROWSER_PROFILE/.geoestate.lock"
flock -n 9
# Chromium can leave these symlinks behind if the VPS shuts down during a run.
rm -f -- "$GEOESTATE_BROWSER_PROFILE"/Singleton{Cookie,Lock,Socket}
# The container has a private /tmp, so files from an earlier container start are stale.
rm -f -- /tmp/.X99-lock /tmp/.X11-unix/X99
Xvfb "$DISPLAY" -screen 0 1280x800x24 -nolisten tcp &
for attempt in $(seq 1 50); do
    test -S /tmp/.X11-unix/X99 && break
    sleep 0.1
done
test -S /tmp/.X11-unix/X99
x11vnc -display "$DISPLAY" -localhost -rfbport 5900 -forever -nopw >/tmp/vnc.log 2>&1 &
websockify --web /usr/share/novnc 6080 127.0.0.1:5900 >/tmp/novnc.log 2>&1 &
exec "$@"
