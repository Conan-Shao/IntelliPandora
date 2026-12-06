#!/usr/bin/env bash
# What a job leaves behind, removed when it ends: the runner calls this through
# ACTIONS_RUNNER_HOOK_JOB_COMPLETED (docs/dev/self-hosted-runner.md). It runs as the
# runner's user. It removes every container and kind cluster on the machine, which is
# right only on a VM that runs nothing but the runner -- never on a shared one.
set -uo pipefail

if command -v kind >/dev/null 2>&1; then
  kind delete clusters --all >/dev/null 2>&1 || true
fi
if command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1; then
  docker ps -aq | xargs -r docker rm -f >/dev/null 2>&1 || true
  docker volume prune -f >/dev/null 2>&1 || true
fi
# emulators left running by a job that was cancelled
pkill -f 'qemu-system' 2>/dev/null || true
if [ -n "${RUNNER_TEMP:-}" ] && [ -d "$RUNNER_TEMP" ]; then
  find "$RUNNER_TEMP" -mindepth 1 -delete 2>/dev/null || true
fi
exit 0
