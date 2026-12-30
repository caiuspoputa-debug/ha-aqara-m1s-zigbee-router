#!/bin/sh
set -eu
umask 077

# Test fixtures set ROOT. On a hub all paths below are absolute.
ROOT="${M1S_TOPIC_SYNC_ROOT:-}"
BASE="$ROOT/data/m1s_router"
BUTTON="$ROOT/data/m1s_button"
BROKER="$BUTTON/m1s_button.conf"
CONF="$BASE/mqtt_io.conf"
SERVICE="$BASE/mqtt_io_service.sh"
COORDINATOR="$ROOT/data/m1s_coordinator"
RUNTIME="$ROOT/tmp/m1s_router_mqtt_io_runtime.conf"
LOG="$ROOT/tmp/m1s_router_mqtt_io.log"
LEGACY_LOCK="$ROOT/tmp/m1s_router_topic_sync.lock"
LOCK="$ROOT/tmp/m1s_router_topic_sync.pid"
MAINTENANCE="$ROOT/tmp/m1s_router_mqtt_uart_maintenance"
PENDING="$ROOT/tmp/m1s_router_mqtt_reload.pending"
BOOT_LOG="$ROOT/tmp/post_init.log"
LUX_RETRY="$ROOT/tmp/m1s_router_mqtt_lux.retried"
WAIT_SECONDS="${M1S_TOPIC_SYNC_WAIT_SECONDS:-20}"
data="${M1S_BROKER_DATA:-}"
checksum="${M1S_BROKER_SUM:-}"
unset M1S_BROKER_DATA M1S_BROKER_SUM

skip() { echo M1S_ROUTER_TOPIC_SYNC_NOT_USED; exit 0; }
defer() { echo M1S_ROUTER_TOPIC_SYNC_DEFERRED; exit 1; }
cleanup() {
    [ -z "$temp" ] || rm -f "$temp" "$temp.backup"
    if [ "$(cat "$LOCK" 2>/dev/null)" = "$$" ]; then rm -f "$LOCK"; fi
}
acquire() {
    # M1S BusyBox 1.22 lacks rmdir. A previous release could leave its
    # empty lock directory until reboot. Honor recent operations in flight.
    if [ -e "$LEGACY_LOCK" ] || [ -L "$LEGACY_LOCK" ]; then
        [ -d "$LEGACY_LOCK" ] && [ ! -L "$LEGACY_LOCK" ] || defer
        [ -z "$(ls -A "$LEGACY_LOCK")" ] || defer
        modified=$(stat -t "$LEGACY_LOCK" | awk '{print $13}')
        now=$(date +%s)
        case "$modified" in ''|*[!0-9]*) defer;; esac
        [ "$((now - modified))" -ge 120 ] || defer
    fi
    # The lock lives in RAM. Only reclaim a lock if its owner is gone.
    [ ! -L "$LOCK" ] || defer
    if [ -f "$LOCK" ]; then
        owner=$(cat "$LOCK") || defer
        case "$owner" in ''|*[!0-9]*) defer;; esac
        if kill -0 "$owner" 2>/dev/null; then defer; fi
        [ "$(cat "$LOCK")" = "$owner" ] || defer
        rm -f "$LOCK" || defer
    fi
    (set -C; echo "$$" > "$LOCK") 2>/dev/null || defer
}
running() {
    service_status=$("$SERVICE" status 2>/dev/null) || return 1
    case "$service_status" in ROUTER_MQTT_IO_RUNNING*) return 0;; *) return 1;; esac
}
topic_ok() {
    [ "$(sed -n 's/^TOPIC_ID=//p' "$RUNTIME" 2>/dev/null | head -n 1)" = "$expected" ]
}
confirmed() {
    [ -f "$LOG" ] && topic_ok && running || return 1
    lines=$(wc -l < "$LOG")
    if [ "$lines" -lt "$((first_line - 1))" ]; then first_line=1; fi
    # Require both messages from the new connection, in order.
    awk -v start="$first_line" '
        NR < start {next}
        /MQTT connected and command topics subscribed/ {connected=1; published=0}
        /initial state, lux and telemetry published/ && connected {published=1}
        /daemon exited/ {connected=0; published=0}
        END {exit !published}
    ' "$LOG"
}
radio_boot_ready() {
    # post_init brings up Telnet before releasing JN5189 and sending the
    # startup frame. Never race it. Older kits do not log these milestones.
    if [ -f "$BOOT_LOG" ] && awk '
        /JN5189 Router reset released/ {released=1; ready=0}
        /Ring light OFF sent/ && released {ready=1}
        END {exit !ready}
    ' "$BOOT_LOG"; then return 0; fi
    if [ ! -r "$ROOT/proc/uptime" ]; then [ -n "$ROOT" ]; return; fi
    awk 'NR==1 {ok=($1+0 >= 120)} END {exit !ok}' "$ROOT/proc/uptime"
}
initial_lux_failed() {
    [ -f "$LOG" ] || return 1
    awk -v start="$1" '
        NR < start {next}
        /MQTT connected and command topics subscribed/ {connected=1; failed=0}
        /initial lux refresh unavailable/ && connected {failed=1}
        /initial state, lux and telemetry published/ {failed=0}
        /daemon exited/ {connected=0; failed=0}
        END {exit !failed}
    ' "$LOG"
}
finish_reload() {
    rm -f "$PENDING" "$LUX_RETRY"
    echo M1S_ROUTER_TOPIC_SYNC_REPAIRED
    exit 0
}

# Check the actual role even when HA still holds an old Router entry.
[ ! -e "$COORDINATOR/dedicated_mode" ] || skip
if [ -x "$COORDINATOR/coordinator_status.sh" ]; then
    role=$("$COORDINATOR/coordinator_status.sh" 2>/dev/null) || defer
    if printf '%s\n' "$role" | grep -q '^role=coordinator$'; then skip; fi
fi
enabled=0
if [ -r "$CONF" ]; then
    enabled="$(sed -n 's/^MQTT_IO_ENABLED=//p' "$CONF" | head -n 1)"
fi
if [ "$enabled" != 1 ] && [ -z "$checksum" ]; then skip; fi
configured="$(sed -n 's/^TOPIC_ID=//p' "$CONF" 2>/dev/null | head -n 1)"
case "$configured" in
    AUTO|auto|'') auto=1;;
    *) auto=0; [ -n "$checksum" ] || skip;;
esac

current_ip=''
for iface in wlan0 eth0; do
    current_ip="$(ifconfig "$iface" 2>/dev/null | sed -n \
        -e 's/.*inet addr:\([0-9.][0-9.]*\).*/\1/p' \
        -e 's/.*inet \([0-9.][0-9.]*\).*/\1/p' | head -n 1)"
    [ -z "$current_ip" ] || break
done
[ -n "$current_ip" ] && [ "$current_ip" = "${M1S_EXPECTED_IPV4:-}" ] || defer
expected="${current_ip##*.}"
if [ "$auto" = 0 ]; then expected="$configured"; fi
case "$expected" in ''|*[!0-9]*) defer;; esac
[ "$expected" -ge 1 ] && [ "$expected" -le 254 ] || defer
case "$WAIT_SECONDS" in ''|*[!0-9]*) defer;; esac

temp=''
acquire
trap cleanup EXIT
trap 'exit 1' HUP INT TERM
if [ -n "$checksum" ]; then
    [ -f "$BROKER" ] && [ ! -L "$BROKER" ] && [ -x "$BUTTON/m1s_mqtt_publish.sh" ] || defer
    # This BusyBox has md5sum but no cmp. Avoid writing flash on a no-op.
    existing=$(md5sum "$BROKER" | cut -d' ' -f1)
    [ -n "$existing" ] || defer
    if [ "$existing" != "$checksum" ]; then
        temp=$(mktemp "$BUTTON/.mqtt.XXXXXX") || defer
        printf '%s' "$data" | base64 -d > "$temp" || defer
        [ -s "$temp" ] && [ "$(md5sum "$temp" | cut -d' ' -f1)" = "$checksum" ] &&
            sh -n "$temp" || defer
        cp -p "$BROKER" "$temp.backup" && chmod 600 "$temp.backup" &&
            mv -f "$temp.backup" "$BROKER.before_shared" || defer
        # The marker precedes the atomic commit. Even if HA loses its reply,
        # an identical file on the next pass cannot hide a missed reload.
        if [ "$enabled" = 1 ]; then
            echo restart > "$PENDING" || defer
            rm -f "$LUX_RETRY"
        fi
        chmod 600 "$temp" && mv -f "$temp" "$BROKER" || defer
        temp=''
    fi
    unset data
    if [ "$enabled" != 1 ]; then
        echo M1S_ROUTER_BROKER_ONLY
        exit 0
    fi
    # Earlier versions could write the new broker without restarting IO.
    # The supervisor rebuilds RUNTIME before launching the daemon.
    if [ ! -e "$PENDING" ] && [ -f "$RUNTIME" ] && [ "$BROKER" -nt "$RUNTIME" ]; then
        echo restart > "$PENDING" || defer
    fi
fi

if [ ! -x "$SERVICE" ]; then
    [ -z "$checksum" ] && skip
    defer
fi
radio_boot_ready || defer
retry_lux=0
if [ "$auto" = 0 ] && [ ! -e "$PENDING" ] && ! initial_lux_failed 1; then
    echo M1S_ROUTER_BROKER_ONLY
    exit 0
fi
if topic_ok; then
    first_line=''
    if [ -e "$PENDING" ]; then
        first_line=$(cat "$PENDING")
    elif running; then
        if initial_lux_failed 1; then
            retry_lux=1
        else
            echo M1S_ROUTER_TOPIC_SYNC_READY
            exit 0
        fi
    fi
    case "$first_line" in
        ''|*[!0-9]*) :;;
        *) # The daemon is already retrying. Do not bounce it every minute.
            if running; then
                if confirmed; then finish_reload; fi
                initial_lux_failed "$first_line" || defer
                retry_lux=1
            fi
            case "$service_status" in ROUTER_MQTT_IO_WAITING*) defer;; esac
            [ ! -e "$LUX_RETRY" ] || defer;;
    esac
fi

# Do not interrupt a WAV receiver, the persistent UART owner or maintenance.
[ ! -e "$MAINTENANCE" ] || defer
listeners=$(netstat -lnt 2>/dev/null) || defer
if printf '%s\n' "$listeners" | grep -q -e ':12347 ' -e ':12348 ' -e ':12349 ' -e ':1886 '; then
    defer
fi
# Reserve a single recovery attempt per failed initial publication. A later
# connection may still complete normally. A broker change resets this guard.
if [ "$retry_lux" = 1 ]; then
    [ ! -e "$LUX_RETRY" ] || defer
    (set -C; echo attempted > "$LUX_RETRY") 2>/dev/null || defer
fi
first_line=1
if [ -f "$LOG" ]; then first_line=$(( $(wc -l < "$LOG") + 1 )); fi
if [ "$retry_lux" = 1 ]; then
    # Keep a numeric cursor even on a failed restart, not a fresh restart request.
    echo "$first_line" > "$PENDING" || defer
else
    echo restart > "$PENDING" || defer
fi
"$SERVICE" restart >"$ROOT/tmp/m1s_router_topic_sync_restart.log" 2>&1 || defer
echo "$first_line" > "$PENDING" || defer
waited=0
while :; do
    if confirmed; then finish_reload; fi
    [ "$waited" -lt "$WAIT_SECONDS" ] || defer
    sleep 1
    waited=$((waited + 1))
done
