#!/usr/bin/env bash
# Shut this self-hosted runner VM down once it has run no job for IDLE_MINUTES.
# Installed as /usr/local/sbin/ipandora-idle-shutdown and run as root every few
# minutes by idle-shutdown.timer (docs/dev/self-hosted-runner.md). On Google Cloud a
# shutdown from inside stops the instance: the CPU and memory stop being billed,
# the disk is kept. Jobs queued while it is off wait on GitHub until it is started.
set -euo pipefail

IDLE_MINUTES="${IDLE_MINUTES:-30}"
STATE="${STATE:-/var/lib/ipandora-runner/last-busy}"
# for the tests: the commands and the uptime file can be replaced
PGREP="${PGREP:-pgrep}"
SHUTDOWN="${SHUTDOWN:-shutdown}"
UPTIME_FILE="${UPTIME_FILE:-/proc/uptime}"

mkdir -p "$(dirname "$STATE")"
# a job is running: the runner has started its worker process
if "$PGREP" -f 'Runner.Worker' >/dev/null 2>&1; then
  touch "$STATE"
  exit 0
fi
[ -f "$STATE" ] || touch "$STATE"

limit=$(( IDLE_MINUTES * 60 ))
uptime_s=$(cut -d. -f1 "$UPTIME_FILE")
idle=$(( $(date +%s) - $(stat -c %Y "$STATE") ))
# just started: give the runner time to pick up the jobs that were queued while it was off
if [ "$uptime_s" -lt "$limit" ] || [ "$idle" -lt "$limit" ]; then
  exit 0
fi
logger -t ipandora-runner "no job for ${idle}s; shutting down" 2>/dev/null || true
"$SHUTDOWN" -h now
