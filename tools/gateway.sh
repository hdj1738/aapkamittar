#!/usr/bin/env bash
# Start the LiteLLM gateway with the project's .env loaded, and keep it alive.
#
#   tools/gateway.sh start     # start in the background and wait for health
#   tools/gateway.sh stop      # stop the gateway
#   tools/gateway.sh status    # report whether it is healthy
#   tools/gateway.sh run       # start in the foreground (Ctrl-C to stop)
#
# The gateway is supervised: if LiteLLM exits (for example after an
# unhandled provider error) it is restarted automatically, because a dead
# gateway turns every orchestrator run into a BLOCKED run.
set -uo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$PROJECT_DIR" || exit 1

PORT="${LITELLM_PORT:-4000}"
PID_FILE="$PROJECT_DIR/.orchestrator/litellm.pid"
LOG_FILE="$PROJECT_DIR/.orchestrator/logs/litellm.log"
CONFIG="${LITELLM_CONFIG:-$PROJECT_DIR/litellm/config.yaml}"
PYTHON="$PROJECT_DIR/.venv/bin/litellm"

mkdir -p "$(dirname "$PID_FILE")" "$(dirname "$LOG_FILE")"

load_env() {
    if [ -f "$PROJECT_DIR/.env" ]; then
        set -a
        # shellcheck disable=SC1091
        . "$PROJECT_DIR/.env"
        set +a
    fi
}

gateway_healthy() {
    curl -sf -m 3 "http://127.0.0.1:${PORT}/health/liveliness" >/dev/null 2>&1
}

stop_gateway() {
    if [ -f "$PID_FILE" ]; then
        local pid
        pid="$(cat "$PID_FILE" 2>/dev/null)"
        if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
            kill "$pid" 2>/dev/null
            sleep 1
            kill -9 "$pid" 2>/dev/null
        fi
        rm -f "$PID_FILE"
    fi
    pkill -f "litellm --config $CONFIG" 2>/dev/null
    echo "gateway stopped"
}

wait_for_health() {
    local waited=0
    while [ "$waited" -lt 90 ]; do
        if gateway_healthy; then
            echo "gateway healthy on http://127.0.0.1:${PORT}"
            return 0
        fi
        sleep 2
        waited=$((waited + 2))
    done
    echo "gateway did not become healthy; see $LOG_FILE" >&2
    return 1
}

start_supervised() {
    load_env
    if gateway_healthy; then
        echo "gateway already healthy on http://127.0.0.1:${PORT}"
        return 0
    fi
    stop_gateway >/dev/null 2>&1

    # nohup + a restart loop keeps the gateway up across provider errors.
    nohup bash -c '
        cd "'"$PROJECT_DIR"'" || exit 1
        while true; do
            "'"$PYTHON"'" --config "'"$CONFIG"'" --port "'"$PORT"'" >> "'"$LOG_FILE"'" 2>&1
            echo "[gateway] litellm exited ($?), restarting in 3s" >> "'"$LOG_FILE"'"
            sleep 3
        done
    ' >/dev/null 2>&1 &
    echo $! > "$PID_FILE"
    wait_for_health
}

case "${1:-start}" in
    start)
        start_supervised
        ;;
    stop)
        stop_gateway
        ;;
    status)
        if gateway_healthy; then
            echo "healthy"
        else
            echo "down"
            exit 1
        fi
        ;;
    run)
        load_env
        exec "$PYTHON" --config "$CONFIG" --port "$PORT"
        ;;
    *)
        echo "usage: $0 {start|stop|status|run}" >&2
        exit 2
        ;;
esac
