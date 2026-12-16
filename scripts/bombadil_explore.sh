#!/bin/sh
# The entrypoint of the "explore" service of web_infra/compose-jenkins.yaml
# (gain#2689, gain#2699).
#
# Bombadil 0.8.x drops each script on an origin that is not 127.0.0.1 or
# *.localhost (antithesishq/bombadil#483), so the app never starts on
# http://frontend. The script forwards 127.0.0.1:8080 to frontend:80
# with socat and runs Bombadil on http://127.0.0.1:8080.

#
# Environment:
#   BOMBADIL_REPORTS       the folder of trace.bin and trace.jsonl
#                          (default /reports)
#   BOMBADIL_FORWARD_WAIT  the most seconds to wait for the forward
#                          (default 10)
#
# The exit code is the one of `bombadil browser test`: 0 for a run
# without violations, 2 for violations, 1 for an error. A failed
# `bombadil trace` turns a 0 into a 1. The script exits 1 without a
# Bombadil run when the forward does not open.

reports="${BOMBADIL_REPORTS:-/reports}"
forward_wait="${BOMBADIL_FORWARD_WAIT:-10}"

# Check the wait before socat starts: $((...)) aborts the shell on a
# value that is not a whole number, and the forward then stays alive.
case "$forward_wait" in
    '' | *[!0-9]*)
        echo "bombadil_explore: BOMBADIL_FORWARD_WAIT must be whole" \
            "seconds for the socat forward, not '${forward_wait}'" >&2
        exit 1
        ;;
esac

socat TCP-LISTEN:8080,bind=127.0.0.1,reuseaddr,fork TCP:frontend:80 &
socat_pid=$!

stop_socat() {
    kill "$socat_pid" 2>/dev/null
    wait "$socat_pid" 2>/dev/null
}

# Each try waits 0.2 s first, so the forward has the time to bind.
tries=$((forward_wait * 5))
while :; do
    sleep 0.2
    if ! kill -0 "$socat_pid" 2>/dev/null; then
        echo "bombadil_explore: socat exited before the forward" \
            "on 127.0.0.1:8080 opened" >&2
        stop_socat
        exit 1
    fi
    if socat -u /dev/null TCP:127.0.0.1:8080,connect-timeout=1 \
        2>/dev/null; then
        break
    fi
    tries=$((tries - 1))
    if [ "$tries" -le 0 ]; then
        echo "bombadil_explore: the socat forward on 127.0.0.1:8080" \
            "did not open in ${forward_wait} s" >&2
        stop_socat
        exit 1
    fi
done

rc=0
bombadil browser test --headless --no-sandbox --time-limit 12m \
    --output-path "$reports/trace.bin" \
    http://127.0.0.1:8080/single-annotation web_e2e/bombadil/gain.ts \
    || rc=$?

if [ -f "$reports/trace.bin" ]; then
    bombadil trace --json "$reports/trace.bin" > "$reports/trace.jsonl" \
        || { [ "$rc" -ne 0 ] || rc=1; }
fi

stop_socat
exit "$rc"
