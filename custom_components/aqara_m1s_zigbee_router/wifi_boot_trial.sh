# Appended only to the common transaction functions by _wifi_change_script.
# The same hook works with a v1 backup lacking a one-shot ticket.
expected_gateway=@EXPECTED_GATEWAY@
next=$pending/next
ticket=$pending/once
consumed=$pending/consumed
dedicated=/data/m1s_coordinator/dedicated_mode

# Tie a fixed status to this trial across reboots. No SSID, key or tool output.
record_boot() {
    printf '%s %s\n' "$token" "$1" > "$pending/last_boot_trial.new" &&
        mv -f "$pending/last_boot_trial.new" "$pending/last_boot_trial"
}
valid_token() {
    case "$1" in ''|*[!0-9a-f]*) return 1;; esac
    [ "${#1}" = 24 ]
}
forget_candidate() {
    rm -f "$ticket" "$ticket.new" "$consumed" "$next/manifest" "$next/ssid" \
        "$next/pass" "$next/mac" "$next/token" "$next/oldip"
}
candidate_ok() {
    owns_trial && verify_snapshot &&
        [ -f "$dedicated" ] && [ ! -L "$next" ] &&
        [ -s "$next/ssid" ] && [ -s "$next/pass" ] &&
        [ "$(cat "$next/token")" = "$token" ] &&
        [ -s "$next/mac" ] &&
        [ "$(cat "$next/ssid")" != "$(cat "$pending/ssid")" ] &&
        (cd "$next" && [ "$(md5sum ssid pass mac token oldip)" = "$(cat manifest)" ])
}
stage_candidate() {
    owns_trial && verify_snapshot && [ ! -L "$next" ] &&
        mkdir -p "$next" && chmod 700 "$next" && forget_candidate &&
        replace_file "$trial/ssid" "$next/ssid" &&
        replace_file "$trial/pass" "$next/pass" &&
        replace_file "$trial/ip" "$next/oldip" &&
        cat /sys/class/net/wlan0/address > "$next/mac" &&
        printf %s "$token" > "$next/token" &&
        (cd "$next" && md5sum ssid pass mac token oldip > manifest) &&
        sync && candidate_ok
}
abort_before_restart() {
    if owns_trial; then
        forget_candidate && sync && disarm
    fi
    release
    rm -r "$trial" 2>/dev/null
}
worker() {
    # Old settings remain active. Only the authenticated GO can issue a ticket.
    trap '' 1
    stage_candidate || { abort_before_restart; return 1; }
    printf %s "$token" > "$lock/ready" || { abort_before_restart; return 1; }
    n=0
    while [ "$n" -lt 30 ]; do
        if [ -f "$lock/go" ] && [ "$(cat "$lock/go")" = "$token" ]; then
            sleep 3
            candidate_ok && properties_match "$pending" &&
                equal_files "$conf" "$pending/network.conf" &&
                associated "$(ssid_text "$(cat "$pending/ssid")")" || break
            echo reboot_requested > "$result"
            record_boot authorized || break
            printf %s "$token" > "$ticket.new" && sync &&
                mv "$ticket.new" "$ticket" && sync || break
            # Keep armed across shutdown. If reboot was refused, cancel locally.
            reboot && sleep 25
            break
        fi
        n=$((n+1))
        sleep 1
    done
    echo boot_trial_cancelled > "$result"
    record_boot cancelled
    abort_before_restart
    return 1
}
restore_early() {
    # Never schedule a second trial or an automatic restart from here.
    rm -f "$ticket" && sync || return 1
    for attempt in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15; do
        if restore_files && forget_candidate && disarm; then
            echo restored_at_boot > "$result"
            return 0
        fi
        sleep 1
    done
    echo boot_restore_incomplete > "$result"
    record_boot restore_incomplete
    return 1
}
boot_ready() {
    # The property service may start slightly later than post_init.
    for attempt in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15; do
        properties_match "$pending" && return 0
        sleep 1
    done
    return 1
}
start_guard() {
    mkdir "$lock" && mkdir "$iplock" || return 1
    nohup /bin/sh "$pending/run" guard "$token" </dev/null >/dev/null 2>&1 &
    guard_pid=$!
    for attempt in 1 2 3 4 5; do
        [ -s "$lock/watching" ] && [ "$(cat "$lock/watching")" = "$token" ] &&
            kill -0 "$guard_pid" 2>/dev/null && return 0
        sleep 1
    done
    return 1
}
apply_at_boot() {
    # Rename and flush BEFORE modifying the STA properties or network.conf.
    # A reset at any later instruction can only enter restore_early.
    fail_step=interrupted
    [ -f "$ticket" ] && [ "$(cat "$ticket")" = "$token" ] &&
        mv "$ticket" "$consumed" && sync || return 1
    fail_step=precheck
    candidate_ok && boot_ready || return 1
    phase ticket_consumed
    record_boot applying || return 1
    [ ! -e "$monitor" ] && equal_files "$conf" "$pending/network.conf" || return 1
    fail_step=guard
    start_guard || return 1
    phase protected
    fail_step=dhcp_setup
    "$mgr" wifi-prepare >/dev/null && [ "$(field MODE)" = dhcp ] &&
        [ "$(field BUTTON_TOPIC_ID)" = "$(sed -n 's/^BUTTON_TOPIC_ID=//p' "$pending/network.conf")" ] &&
        [ "$(field WIFI_MAC)" = "$(sed -n 's/^WIFI_MAC=//p' "$pending/network.conf")" ] || return 1
    phase dhcp_staged
    fail_step=profile
    stage_properties "$next" && properties_match "$next" && candidate_ok || return 1
    fail_step=guard
    kill -0 "$guard_pid" 2>/dev/null || return 1
    phase station_staged
    echo testing_at_boot > "$result"
    printf %s "$token" > "$lock/go"
}
boot_entry() {
    [ -f "$pending/armed" ] || return 0
    token=$(cat "$pending/armed")
    if valid_token "$token" && apply_at_boot; then
        # The unmodified remainder of post_init now starts fw_manager -r.
        return 0
    fi
    if [ -n "$guard_pid" ]; then
        echo cancel > "$lock/cancel"
    fi
    # Do not let the recovery boot overwrite the first observed failure.
    case "$(cat "$pending/last_boot_trial" 2>/dev/null)" in
        "$token rollback_"*) :;;
        *) record_boot "rollback_${fail_step:-interrupted}";;
    esac
    restore_early
    restored_rc=$?
    [ -z "$guard_pid" ] || release
    return "$restored_rc"
}
route_valid() {
    reason=association
    associated "$target" || return 1
    reason=identity
    [ "$(cat "$next/mac")" = "$(cat /sys/class/net/wlan0/address)" ] || return 1
    reason=lease
    addr=$(ip_now)
    [ -n "$addr" ] && [ "$addr" != "$(cat "$next/oldip")" ] &&
        [ "$(field MODE)" = dhcp ] || return 1
    reason=gateway
    [ "$(gw_now)" = "$expected_gateway" ] && address_ok "$addr" "$expected_gateway" || return 1
    reason=profile
    properties_match "$next" || return 1
    reason=telnet
    netstat -ant | awk -v ip="$addr" '($4=="0.0.0.0:23" || $4==":::23" || $4==ip ":23") && $6=="LISTEN" {ok=1} END{exit !ok}' || return 1
    reason=stability
    return 0
}
validate_trial() {
    target=$(ssid_text "$(cat "$next/ssid")") || return 1
    phase waiting_for_sta
    i=0
    while [ "$i" -lt 45 ]; do
        owns_trial || return 1
        if route_valid; then
            lease=$addr
            phase stability
            for sample in 1 2 3; do
                sleep 5
                route_valid && [ "$addr" = "$lease" ] || return 1
            done
            candidate_ok && owns_trial || return 1
            phase commit
            reason=commit
            save_profile "$next" && route_valid && [ "$addr" = "$lease" ] || return 1
            reason=commit
            candidate_ok || return 1
            phase validated
            forget_candidate && sync && disarm || return 1
            record_boot confirmed
            echo "confirmed $lease" > "$result"
            phase confirmed
            release
            return 0
        fi
        sleep 2
        i=$((i+1))
    done
    return 1
}
guard() {
    trap '' 1
    owns_trial && [ -f "$consumed" ] && [ "$(cat "$consumed")" = "$token" ] &&
        [ ! -e "$ticket" ] || return 1
    printf %s "$token" > "$lock/watching" || return 1
    i=0
    while [ "$i" -lt 40 ]; do
        [ ! -e "$lock/cancel" ] && owns_trial || return 0
        if [ -f "$lock/go" ] && [ "$(cat "$lock/go")" = "$token" ]; then
            validate_trial && return 0
            break
        fi
        sleep 1
        i=$((i+1))
    done
    if owns_trial && [ ! -e "$ticket" ] && [ ! -e "$lock/cancel" ]; then
        # Keep the durable snapshot armed even if the restoration is interrupted.
        phase rollback
        record_boot "rollback_${reason:-startup}"
        echo restoring > "$result"
        restore_files || phase restore_pending_boot
        sync
        reboot
    fi
}
case "$1" in
    boot) boot_entry; exit $?;;
esac
valid_token "$token" || exit 1
case "$1" in
    prepare)
        [ -f "$dedicated" ] && [ ! -L "$next" ] &&
            which reboot >/dev/null 2>&1 && which netstat >/dev/null 2>&1 &&
            grep -q 'fw_manager.sh -r' "$post" &&
            [ -x /bin/wifi_start.sh ] &&
            df -k /data | awk 'END {exit !($(NF-2)+0 >= 512)}' ||
            { echo M1S_WIFI_BOOT_ROLE; exit 1; }
        current=$(gw_now)
        [ -n "$current" ] && [ "$current" != "$expected_gateway" ] ||
            { echo M1S_WIFI_BOOT_GATEWAY; exit 1; }
        prepare "$3";;
    worker) worker;;
    guard) guard;;
    start)
        owns_trial && [ "$(cat "$lock/ready")" = "$token" ] &&
            printf %s "$token" > "$lock/go" &&
            printf '\nM1S_WIFI_STARTED_%s\n' "$token";;
    *) exit 1;;
esac
