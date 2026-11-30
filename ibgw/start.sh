#!/bin/bash
# Fly's private network between apps is IPv6, and the image's own relay listens on IPv4 only: one
# more relay, from the private network to the gateway's API (which takes local connections only):
# the paper account's on 4002, the real one's on 4001 (TRADING_MODE, set by the deploy workflow).
# Nothing here is public: the app has no public ports.
API=4002
[ "$TRADING_MODE" = "live" ] && API=4001
(
  while true; do
    socat TCP6-LISTEN:4006,fork,reuseaddr TCP4:127.0.0.1:$API
    sleep 2
  done
) &
# IBC's command server (Atlas's "connect again", the owner 29.10.2026: his login on the IBKR app takes the
# gateway's, and Polybot asks IBC to log in again): on the gateway itself only, relayed like the API, on
# 7463 of the private network.
TMPL="${IBC_INI_TMPL:-/home/ibgateway/ibc/config.ini.tmpl}"
if [ -f "$TMPL" ]; then
  sed -i -e 's/^CommandServerPort=.*/CommandServerPort=7462/' -e 's/^BindAddress=.*/BindAddress=127.0.0.1/' "$TMPL"
fi
(
  while true; do
    socat TCP6-LISTEN:7463,fork,reuseaddr TCP4:127.0.0.1:7462
    sleep 2
  done
) &
# The gateway's settings (jts.ini, its per-user folder with the autorestart file, IBC's PAUSE/COLDRESTART
# flags) on the app's Fly volume (fly.toml [mounts], TWS_SETTINGS_PATH). Fly mounts it owned by root and the
# image runs as ibgateway (uid 1000, passwordless sudo in the image): hand it over. If it still can't be
# written, the settings stay on the machine's own disk, as before the volume, rather than no login at all.
if [ -n "$TWS_SETTINGS_PATH" ]; then
  mkdir -p "$TWS_SETTINGS_PATH" 2>/dev/null || sudo -n mkdir -p "$TWS_SETTINGS_PATH" || true
  if [ "$(id -u)" = 0 ]; then chown -R 1000:1000 "$TWS_SETTINGS_PATH" || true
  else sudo -n chown -R "$(id -u):$(id -g)" "$TWS_SETTINGS_PATH" || true; fi
  if touch "$TWS_SETTINGS_PATH/.w" 2>/dev/null; then
    rm -f "$TWS_SETTINGS_PATH/.w"
    echo ".> Settings volume: $TWS_SETTINGS_PATH: $(df -h "$TWS_SETTINGS_PATH" | tail -n 1)"
  else
    echo ".> SETTINGS VOLUME NOT WRITABLE ($TWS_SETTINGS_PATH): settings on the machine's own disk"
    unset TWS_SETTINGS_PATH
  fi
fi
# A stop (deploy, "fly machine restart", host maintenance: Fly sends SIGINT) while the gateway is logged in
# (its API port answers): IBC's PAUSE first, so the gateway writes its session (the autorestart file) to the
# volume and the next start resumes it with no approval. Logged out (the API port closed, the watch's
# "refused"), or no answer within 95 s: stopped as before, and the next start is a full login.
/home/ibgateway/scripts/run.sh &
RUN=$!
stop_gateway() {
  trap '' INT TERM
  if [ -n "$TWS_SETTINGS_PATH" ] && (exec 3<>"/dev/tcp/127.0.0.1/$API") 2>/dev/null; then
    echo ".> Stop asked while logged in: PAUSE to IBC (the session kept for the next start)"
    printf 'PAUSE\n' | socat -t 5 - TCP4:127.0.0.1:7462 || true
    for _ in $(seq 1 95); do kill -0 "$RUN" 2>/dev/null || break; sleep 1; done
  fi
  if kill -0 "$RUN" 2>/dev/null; then
    echo ".> Stopping the gateway (no session kept)"
    kill -TERM "$RUN"
  fi
}
trap stop_gateway INT TERM
wait "$RUN"; RC=$?
while kill -0 "$RUN" 2>/dev/null; do wait "$RUN"; RC=$?; done
exit $RC
