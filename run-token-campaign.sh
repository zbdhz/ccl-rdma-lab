#!/usr/bin/env bash
# Serial, resumable. Keep every failure in its original run directory.
set -eu
cd "$(dirname "$0")"
mkdir -p results/token-a2av logs
exec 9>results/token-a2av/campaign.lock
flock -n 9 || { echo "A campaign is already running"; exit 1; }
status=0
run_batch() {
    suite=$1
    shift
    echo "Starting $suite"
    if ! python3 -u run-token-a2av.py run --suite "$suite" --jobs 1 --seeds "$@" --manifest "results/token-a2av/$suite/batch.json"; then
        echo "Review failures in $suite"
        status=1
    fi
}
run_batch fault64 11
run_batch main1024 11 23 37
run_batch fault 11
run_batch coverage 11 23 37
run_batch mechanism64 11 23 37
echo "Campaign exit $status"
exit "$status"
