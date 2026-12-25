#!/bin/sh
# HA Wi-Fi transaction for the M1S Gen 1 /24 manager. No Wi-Fi commands
# during boot recovery: the original stock boot brings up the restored STA.
umask 077
export LC_ALL=C
net=/data/m1s_network
conf=$net/network.conf
mgr=$net/network_manager.sh
safe=/data/m1s_wifi/safe
post=/data/scripts/post_init.sh
pending=$net/wifi-rescue-v1
lock=/tmp/m1s_wifi_switch
iplock=/tmp/m1s_network.lock
token=$2
trial=/tmp/m1s_trial_$token
hook='if [ -f /data/m1s_network/wifi-rescue-v1/armed ]; then /bin/sh /data/m1s_network/wifi-rescue-v1/run boot >/tmp/m1s_wifi_boot.log 2>&1; fi'
result=/tmp/m1s_wifi_result
monitor=/tmp/m1s_network_monitor.pid

sum_file() { md5sum "$1" | awk '{print $1}'; }
equal_files() {
    [ -s "$1" ] && [ -s "$2" ] && [ "$(sum_file "$1")" = "$(sum_file "$2")" ]
}
replace_file() {
    equal_files "$1" "$2" && return 0
    cp "$1" "$2.m1s-new" && chmod 600 "$2.m1s-new" &&
        equal_files "$1" "$2.m1s-new" && mv -f "$2.m1s-new" "$2"
}
prop() {
    [ "$(getprop "$1")" = "$2" ] || setprop "$1" "$2" || return 1
    [ "$(getprop "$1")" = "$2" ]
}
persist() {
    prop persist.app.wifi_ssid "$(cat "$1/ssid")" &&
        prop persist.app.wifi_passphrase "$(cat "$1/pass")" &&
        replace_file "$1/ssid" "$safe/ssid" && replace_file "$1/pass" "$safe/pass" &&
        sync
}
restore_files() {
    verify_snapshot || return 1
    replace_file "$pending/network.conf" "$conf" && persist "$pending"
}
verify_snapshot() {
    # Some BusyBox builds have md5sum without the -c option.
    (cd "$pending" && [ -s manifest ] && [ -s ssid ] && [ -s pass ] &&
        [ -s network.conf ] && [ "$(md5sum ssid pass network.conf)" = "$(cat manifest)" ])
}
disarm() {
    # The old image must remain intact until every write has reached flash.
    sync && mv "$pending/armed" "$pending/done" && sync || return 1
    # Cleanup cannot undo a durable commit. The nonsecret rescue code may
    # itself be running here, and remains available for the next trial.
    rm -f "$pending/pass" "$pending/ssid" "$pending/network.conf" "$pending/manifest" || true
}
boot_restore() {
    [ -f "$pending/armed" ] || return 0
    for attempt in 1 2 3 4 5; do
        if restore_files && disarm; then
            echo restored_at_boot > "$result"
            return 0
        fi
        sleep 1
    done
    echo boot_restore_incomplete > "$result"
    return 1
}

ip_now() { ifconfig wlan0 | sed -n 's/.*inet addr:\([^ ]*\).*/\1/p' | head -n 1; }
gw_now() { route -n | awk '$1=="0.0.0.0" && $8=="wlan0" {print $2; exit}'; }
field() { sed -n "s/^$1=//p" "$conf"; }
wifi() { wpa_cli -i wlan0 "$@" 2>/dev/null; }
wifi_ok() { [ "$(wifi "$@")" = OK ]; }
# wpa_supplicant status uses printf_encode on non-printable SSID bytes.
ssid_text() {
    printf %s "$1" | awk 'BEGIN{for(i=1;i<256;i++) n[sprintf("%c",i)]=i}
      {for(i=1;i<=length($0);i++){c=substr($0,i,1)
       if(c=="\\" || c=="\"") printf "\\%s", c
       else if(n[c]<32 || n[c]>126) printf "\\x%02x", n[c]
       else printf "%s", c}}'
}
associated() {
    [ -n "$1" ] && [ -n "$2" ] || return 1
    status=$(wifi status) || return 1
    [ "$(printf '%s\n' "$status" | sed -n 's/^wpa_state=//p')" = COMPLETED ] &&
        [ "$(printf '%s\n' "$status" | sed -n 's/^ssid=//p')" = "$1" ] &&
        [ "$(printf '%s\n' "$status" | sed -n 's/^id=//p')" = "$2" ]
}
wait_link() {
    tries=0
    while [ "$tries" -lt "$3" ]; do
        associated "$1" "$2" && return 0
        sleep 1
        tries=$((tries+1))
    done
    return 1
}
address_ok() {
    # A host lease and a distinct gateway on the same /24, even offline.
    ifconfig wlan0 | grep -q 'Mask:255\.255\.255\.0' || return 1
    awk -v ip="$1" -v gw="$2" 'function valid(ip,a,   i) {
        if(split(ip,a,"[.]")!=4) return 0
        for(i=1;i<=4;i++) if(a[i]!~/^[0-9]+$/ || a[i]+0>255) return 0
        return a[1]+0>0 && a[1]+0<224 && a[1]+0!=127 && !(a[1]==169 && a[2]==254) &&
               a[4]+0>0 && a[4]+0<255
    }
    BEGIN {exit !(valid(ip,x) && valid(gw,y) && x[1]==y[1] && x[2]==y[2] &&
                  x[3]==y[3] && x[4]!=y[4])}' || return 1
    case "$1" in 192.168.1.1|192.168.49.1) return 1;; esac
    ping -c 1 -W 2 "$2" >/dev/null 2>&1
}

# A single early hook. Preserve the existing Router/Coordinator boot body,
# permissions and previous file, and refuse an unfamiliar boot sequence.
install_hook() {
    [ -f "$post" ] && [ ! -L "$post" ] && [ -x "$post" ] || return 1
    [ "$(head -n 1 "$post")" = '#!/bin/sh' ] || return 1
    grep -q '^log "post_init start"$' "$post" &&
        grep -q '/data/m1s_network/network_manager.sh boot' "$post" &&
        /bin/sh -n "$post" || return 1
    if grep -q 'wifi-rescue-v1' "$post"; then
        [ "$(sed -n '2p' "$post")" = "$hook" ]
        return
    fi
    [ ! -e "$post.before-wifi-v1" ] && cp -p "$post" "$post.before-wifi-v1"
    equal_files "$post" "$post.before-wifi-v1" || return 1
    tmp=$post.wifi-new
    cp -p "$post" "$tmp" &&
        { head -n 1 "$post" && printf '%s\n' "$hook" && sed '1d' "$post"; } > "$tmp" &&
        /bin/sh -n "$tmp" && [ "$(sed -n '2p' "$tmp")" = "$hook" ] &&
        [ "$(sed '2d' "$tmp" | md5sum | awk '{print $1}')" = "$(sum_file "$post")" ] &&
        sync && mv -f "$tmp" "$post" && sync &&
        [ "$(sed -n '2p' "$post")" = "$hook" ]
}
snapshot() {
    mkdir -p "$pending" && chmod 700 "$pending" &&
        cp "$0" "$pending/run" && equal_files "$0" "$pending/run" &&
        cp "$safe/ssid" "$pending/ssid" && equal_files "$safe/ssid" "$pending/ssid" &&
        cp "$safe/pass" "$pending/pass" && equal_files "$safe/pass" "$pending/pass" &&
        cp "$conf" "$pending/network.conf" && equal_files "$conf" "$pending/network.conf" &&
        (cd "$pending" && md5sum ssid pass network.conf > manifest) && verify_snapshot &&
        sync && printf %s "$token" > "$pending/armed.new" &&
        mv "$pending/armed.new" "$pending/armed" && sync
}

release() {
    rm -r "$iplock" "$lock" 2>/dev/null
}
dhcp_handler() {
    # M1S BusyBox advertises a default path which can be absent. Its
    # sample.script delegates to that same missing directory.
    dhcp_script=/etc/udhcp/simple.script
    if [ ! -x "$dhcp_script" ] ||
       [ "$(sum_file "$dhcp_script")" != e218c81823fe35bac22251bf77306213 ]; then
        dhcp_script=/usr/share/udhcpc/default.script
    fi
    [ -f "$dhcp_script" ] && [ -x "$dhcp_script" ] && /bin/sh -n "$dhcp_script"
}
preflight() {
    [ ! -f "$pending/armed" ] && [ ! -e /tmp/m1s_network.pending ] &&
        [ ! -e /data/m1s_wifi/ha_wifi_change.lock ] &&
        [ ! -e /data/m1s_wifi/candidate/ssid ] &&
        [ ! -e /data/m1s_wifi/ap_hold ] || return 2
    [ "$(cat /sys/class/net/wlan0/address)" = "$1" ] || return 3
    for tool in wpa_cli mbasis_cli udhcpc getprop setprop sync nohup ping ifconfig route md5sum \
                awk sed grep cut head tr ps cat cp mv mkdir chmod rm base64 sleep; do
        which "$tool" >/dev/null 2>&1 || return 4
    done
    dhcp_handler || return 7
    [ -x "$mgr" ] && [ "$(sum_file "$mgr")" = 186d81b3f459c43463d25103cda835ac ] &&
        [ -x /data/m1s_wifi/wifi_apply_candidate.sh ] || return 4
    [ "$(getprop persist.app.cloud_provisioned)" = true ] ||
        [ "$(getprop persist.app.hap_provisioned)" = true ] ||
        [ "$(getprop persist.app.hap_keepalive)" = true ] || return 5
    [ ! -L "$pending" ] && [ ! -L "$conf" ] && [ ! -L "$safe" ] &&
        [ -s "$safe/ssid" ] && [ -s "$safe/pass" ] && [ -s "$conf" ] &&
        [ "$(getprop persist.app.wifi_ssid)" = "$(cat "$safe/ssid")" ] &&
        [ "$(getprop persist.app.wifi_passphrase)" = "$(cat "$safe/pass")" ] || return 5
    old_id=$(wifi status | sed -n 's/^id=//p')
    case "$old_id" in ''|*[!0-9]*) return 4;; esac
    label=$(ssid_text "$(cat "$safe/ssid")") && associated "$label" "$old_id" || return 5
    old_ip=$(ip_now)
    old_gw=$(gw_now)
    address_ok "$old_ip" "$old_gw" || return 5
    case "$(field MODE)" in
        static) [ "$(field STATIC_IP)" = "$old_ip" ] && [ "$(field GATEWAY)" = "$old_gw" ] &&
                [ "$(field NETMASK)" = 255.255.255.0 ] || return 5;;
        dhcp) :;;
        *) return 5;;
    esac
    printf '%s\n' "$old_id" > "$trial/id" && printf '%s\n' "$old_ip" > "$trial/ip" || return 5
    install_hook || return 6
    snapshot || return 5
}
prepare() {
    mkdir "$lock" 2>/dev/null || { echo M1S_WIFI_BUSY; return 1; }
    if ! mkdir "$iplock" 2>/dev/null; then
        rm -r "$lock"
        echo M1S_WIFI_BUSY
        return 1
    fi
    preflight "$1"
    rc=$?
    if [ "$rc" != 0 ]; then
        release
        case "$rc" in
            2) echo M1S_WIFI_BUSY;;
            3) echo M1S_WIFI_IDENTITY;;
            4) echo M1S_WIFI_UNSUPPORTED;;
            6) echo M1S_WIFI_BOOT;;
            7) echo M1S_WIFI_DHCP;;
            *) echo M1S_WIFI_UNSAFE;;
        esac
        return 1
    fi
    nohup /bin/sh "$trial/run" worker "$token" </dev/null >/dev/null 2>&1 &
    pid=$!
    for attempt in 1 2 3 4 5; do
        if [ -f "$lock/ready" ] && kill -0 "$pid" 2>/dev/null; then
            printf '\nM1S_WIFI_READY_%s\n' "$token"
            return 0
        fi
        sleep 1
    done
    # Without a matching go file the worker cannot change the network.
    if ! kill -0 "$pid" 2>/dev/null; then disarm; release; fi
    echo M1S_WIFI_WORKER
    return 1
}

stop_monitor() {
    [ -s "$monitor" ] || return 0
    pid=$(cat "$monitor")
    case "$pid" in ''|*[!0-9]*|0|1) return 1;; esac
    if kill -0 "$pid" 2>/dev/null; then
        tr '\000' ' ' < "/proc/$pid/cmdline" | grep -q 'network_manager.sh _monitor' || return 1
        kill "$pid" || return 1
        sleep 1
        kill -0 "$pid" 2>/dev/null && return 1
    fi
    rm -f "$monitor"
}
clear_lease() {
    # Never let an existing lease or the old static address count as success.
    for pid in $(ps w | awk '/[u]dhcpc/ && /wlan0/ {print $1}'); do
        case "$pid" in ''|*[!0-9]*|0|1) continue;; esac
        tr '\000' ' ' < "/proc/$pid/cmdline" | grep -q 'udhcpc .*wlan0' && kill "$pid"
    done
    sleep 1
    ifconfig wlan0 0.0.0.0 up || return 1
    case "$(ip_now)" in ''|0.0.0.0) return 0;; *) return 1;; esac
}
bounded() {
    # This BusyBox has no timeout applet.
    seconds=$1
    shift
    "$@" >/dev/null 2>&1 &
    child=$!
    while kill -0 "$child" 2>/dev/null; do
        if [ "$seconds" -le 0 ]; then
            kill -9 "$child" 2>/dev/null
            wait "$child" 2>/dev/null
            return 1
        fi
        sleep 1
        seconds=$((seconds-1))
    done
    wait "$child"
}
dhcp() {
    clear_lease && bounded 25 udhcpc -i wlan0 -s "$dhcp_script" -n -q -t 4 -T 3 "$@"
}
verify_lease() {
    associated "$new_label" "$new_id" && [ "$(ip_now)" = "$lease" ] &&
        [ "$(gw_now)" = "$gateway" ] && address_ok "$lease" "$gateway"
}
try_wifi() {
    dhcp_handler || return 1
    # add_network creates a disabled, RAM-only profile. Never save_config.
    new_id=$(wifi add_network) || return 1
    case "$new_id" in ''|*[!0-9]*) new_id=''; return 1;; esac
    [ "$new_id" != "$old_id" ] || { new_id=''; return 1; }
    wifi_ok set_network "$new_id" ssid "\"$(cat "$trial/ssid")\"" &&
        wifi_ok set_network "$new_id" key_mgmt WPA-PSK &&
        wifi_ok set_network "$new_id" psk "\"$(cat "$trial/pass")\"" &&
        wifi_ok set_network "$new_id" scan_ssid 1 || return 1
    associated "$old_label" "$old_id" && verify_snapshot &&
        equal_files "$conf" "$pending/network.conf" || return 1
    stop_monitor || return 1
    changed=yes
    wifi_ok select_network "$new_id" && wait_link "$new_label" "$new_id" 35 || return 1
    dhcp || return 1
    lease=$(ip_now)
    gateway=$(gw_now)
    verify_lease || return 1
    sleep 5
    verify_lease || return 1

    # Only now can any of the original persistent settings change. The boot
    # marker covers every individual write, including the final connectivity check.
    "$mgr" wifi-prepare >/dev/null && [ "$(field MODE)" = dhcp ] &&
        persist "$trial" && verify_lease && disarm
}
rollback() {
    restore_files || return 1
    if [ "$changed" = yes ]; then
        wifi_ok select_network "$old_id" || true
        [ -z "$new_id" ] || wifi_ok remove_network "$new_id" || true
        if ! wait_link "$old_label" "$old_id" 12; then
            bounded 18 mbasis_cli -nwk -c wlan0 "$(getprop persist.sys.wlan_mac)" \
                "$(cat "$pending/ssid")" "$(cat "$pending/pass")" 0 || true
            old_id=$(wifi status | sed -n 's/^id=//p')
        fi
        if [ "$(field MODE)" = static ]; then
            "$mgr" _activate-static || return 1
            [ "$(ip_now)" = "$(cat "$trial/ip")" ] || return 1
        else
            dhcp -r "$(cat "$trial/ip")" || return 1
        fi
        wait_link "$old_label" "$old_id" 15 && address_ok "$(ip_now)" "$(gw_now)" || return 1
    elif [ -n "$new_id" ]; then
        wifi_ok remove_network "$new_id" || true
    fi
    disarm
}
owns_trial() {
    [ -f "$pending/armed" ] && [ "$(cat "$pending/armed")" = "$token" ]
}
worker_cleanup() {
    trap - 0 1 2 3 15
    if owns_trial; then
        if rollback; then
            echo restored > "$result"
        else
            echo restore_pending_boot > "$result"
        fi
    fi
    rm -r "$trial" 2>/dev/null
    release
}
worker() {
    owns_trial || return 1
    changed=no
    new_id=''
    trap worker_cleanup 0
    trap 'exit 1' 2 3 15
    trap '' 1
    old_id=$(cat "$trial/id")
    old_label=$(ssid_text "$(cat "$pending/ssid")") || return 1
    new_label=$(ssid_text "$(cat "$trial/ssid")") || return 1
    [ -n "$old_label" ] && [ -n "$new_label" ] || return 1
    printf %s "$token" > "$lock/ready" || return 1
    n=0
    while [ "$n" -lt 30 ]; do
        if [ -f "$lock/go" ] && [ "$(cat "$lock/go")" = "$token" ]; then
            echo testing > "$result"
            sleep 3
            owns_trial && try_wifi || return 1
            echo "confirmed $lease" > "$result"
            return 0
        fi
        sleep 1
        n=$((n+1))
    done
    return 1
}
case "$1" in
    boot) boot_restore; exit $?;;
esac
case "$token" in ''|*[!a-f0-9]*) exit 1;; esac
[ "${#token}" = 24 ] || exit 1
case "$1" in
    prepare) prepare "$3";;
    worker) worker;;
    start)
        owns_trial && [ "$(cat "$lock/ready")" = "$token" ] &&
            printf %s "$token" > "$lock/go" &&
            printf '\nM1S_WIFI_STARTED_%s\n' "$token";;
    *) exit 1;;
esac
