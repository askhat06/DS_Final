#!/bin/sh
# NFR-5 demo: kill one API replica under load, then bring it back.
#   sh scripts/chaos_kill_replica.sh            (defaults: app2, kill at 20 s, restart at 40 s)
# Run it in parallel with benchmarks/k6_failover.js.
set -e
SERVICE=${1:-app2}
KILL_AT=${KILL_AT:-20}
RESTART_AT=${RESTART_AT:-40}
CONTAINER=$(docker compose ps -q "$SERVICE")

sleep "$KILL_AT"
echo "$(date +%T) docker kill $SERVICE"
docker kill "$CONTAINER" >/dev/null
sleep $((RESTART_AT - KILL_AT))
echo "$(date +%T) docker compose start $SERVICE"
docker compose start "$SERVICE" >/dev/null
echo "$(date +%T) $SERVICE restarted"
